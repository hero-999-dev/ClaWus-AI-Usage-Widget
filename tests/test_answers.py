"""Offline tests: an answer ClaWus does not recognise never replaces a good reading. The clock, the logins and
the answers are fakes; nothing leaves a temporary folder."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import collectors
import office_bridge
import widget
import sandbox  # noqa: F401

START = 1_800_000_000.0
CLEAN = dict(at=0.0, ok=0.0, data=None, retry=0.0, why=None)


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def model(name, percent):
    return {'kind': 'weekly_scoped', 'percent': percent, 'resets_at': iso(START + 3 * 86400),
            'scope': {'model': {'display_name': name}}}


def claude(**change):
    """A whole answer of the usage service; a field set to ... is left out."""
    data = {'five_hour': {'utilization': 20.0, 'resets_at': iso(START + 4 * 3600)},
            'seven_day': {'utilization': 60.0, 'resets_at': iso(START + 3 * 86400)},
            'limits': [{'kind': 'weekly_all', 'percent': 60}, model('Fable', 40)], **change}
    return {k: v for k, v in data.items() if v is not ...}


class Answers(unittest.TestCase):
    """One service that answers `self.body` at the time `self.now`."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.snap = self.home / 'snapshot.json'
        (self.home / '.claude').mkdir()
        (self.home / '.claude' / '.credentials.json').write_text(
            json.dumps({'claudeAiOauth': {'accessToken': 'not-real'}}), encoding='utf-8')
        self.now, self.body, self.asked = START, None, 0
        self.log = mock.Mock()
        for p in (mock.patch('time.time', lambda: self.now),
                  mock.patch.object(collectors, 'HOME', self.home),
                  mock.patch.object(collectors, '_snapshot_path', return_value=self.snap),
                  mock.patch.object(collectors, '_dbg', self.log),
                  mock.patch.object(collectors, '_cursor_token', return_value=('not-real', 'pro')),
                  mock.patch.object(collectors, '_mistral_key', return_value='not-real'),
                  mock.patch.object(collectors, '_response', self.answer),
                  mock.patch.dict(collectors._remote_cache, CLEAN, loaded=True),
                  mock.patch.dict(collectors._cursor_cache, CLEAN, session=None),
                  mock.patch.dict(collectors._mistral_cache, CLEAN)):
            p.start()
            self.addCleanup(p.stop)

    def answer(self, req, _timeout=15):
        self.asked += not req.full_url.endswith('/subscription')
        if isinstance(self.body, Exception):
            raise self.body
        reply = mock.MagicMock(headers={})
        reply.__enter__.return_value = reply
        reply.read.return_value = json.dumps(self.body).encode()
        return reply

    def ask(self, read, body, after=0):
        self.now += after
        self.body = body
        return read() or {}

    def logged(self):
        return [call.args[0] for call in self.log.call_args_list]


class Claude(Answers):
    def usage(self, body, after=0):
        return self.ask(collectors.claude_remote_usage, body, after)

    def pcts(self, res):
        return {w: res[w]['pct'] for w in ('h5', 'week', 'month') if w in res}

    def test_an_answer_without_a_known_field_keeps_everything(self):
        self.usage(claude())
        saved = self.snap.read_bytes()
        for n, body in enumerate(({}, {'usage': {'five_hour': 3}}, [], [1], None, 'text', 5,
                                  {'spend': {'balance': {'amount_minor': 1250, 'exponent': 2}}},
                                  {'limits': [model('Fable', 'x')]})):
            with self.subTest(body=body):
                collectors._remote_cache['retry'] = 0.0
                res = self.usage(body, 240)
                self.assertEqual(self.pcts(res), {'h5': 20.0, 'week': 60.0, 'month': 40.0})
                self.assertEqual(self.snap.read_bytes(), saved)
                self.assertEqual(collectors.measured_at()['claude'], START)
                self.assertEqual(res['h5'].get('note'), f'read {4 * (n + 1)}m ago' if n > 1 else None)

    def test_an_unknown_answer_is_asked_again_after_two_minutes_and_logged_once(self):
        self.usage(claude())
        self.usage({'secret': 'content'}, 200)
        for _ in range(3):
            self.usage({'secret': 'content'}, 30)
        self.assertEqual(self.asked, 2)
        self.usage({'secret': 'content'}, 30)
        self.assertEqual(self.asked, 3)
        self.assertEqual(len(self.logged()), 1)
        self.assertIn('five_hour missing', self.logged()[0])
        self.assertNotIn('content', self.logged()[0])
        self.assertEqual(self.usage(claude(five_hour={'utilization': 33}), 200)['h5']['pct'], 33)
        self.usage({}, 200)
        self.assertEqual(len(self.logged()), 2)                 # new after a good answer

    def test_a_missing_window_keeps_its_reading_and_its_own_time(self):
        self.usage(claude())
        res = self.usage(claude(five_hour={'utilization': 25.0}, seven_day=...), 1800)
        self.assertEqual(self.pcts(res), {'h5': 25.0, 'week': 60.0, 'month': 40.0})
        self.assertEqual([res[w]['observed'] for w in ('h5', 'week', 'month')], [START + 1800, START, START + 1800])
        self.assertEqual((res['h5'].get('note'), res['week'].get('note')), (None, 'read 30m ago'))
        res = self.usage(claude(five_hour={'utilization': 26.0}, seven_day=...), 1800)
        self.assertEqual((res['week']['observed'], res['week']['note']), (START, 'read 60m ago'))

    def test_null_means_that_there_is_no_such_limit(self):
        for body in (claude(five_hour=None), claude(five_hour={'utilization': None})):
            collectors._remote_cache.update(CLEAN)
            self.usage(claude())
            self.assertEqual(self.pcts(self.usage(body, 200)), {'week': 60.0, 'month': 40.0})
            self.assertEqual(list(json.loads(self.snap.read_text('utf-8'))['data']), ['week', 'month', 'scoped'])
        for limits in ([], [{'kind': 'weekly_all', 'percent': 60}]):
            self.usage(claude(), 200)
            res = self.usage(claude(limits=limits), 200)
            self.assertEqual((self.pcts(res), 'scoped' in res), ({'h5': 20.0, 'week': 60.0}, False))
        self.assertEqual(self.logged(), [])

    def test_no_limits_at_all_is_an_answer(self):
        self.usage(claude())
        nothing = {'five_hour': None, 'seven_day': None, 'limits': []}
        self.assertEqual(self.usage(nothing, 200), {})
        self.usage(nothing, 60)
        self.assertEqual((self.asked, self.logged()), (2, []))
        collectors._remote_cache.update(CLEAN, loaded=False)
        self.assertEqual(self.usage(OSError()), {})              # not brought back by a restart

    def test_values_of_the_wrong_kind_are_no_readings(self):
        for bad in ('20', True, float('nan'), float('inf'), [20], {'value': 20}, -1, 10 ** 400):
            for body in (claude(five_hour={'utilization': bad}), claude(seven_day={'utilization': bad}),
                         claude(limits=[model('Fable', bad)])):
                with self.subTest(body=str(body)[:300]):
                    collectors._remote_cache.update(CLEAN)
                    self.usage(claude())
                    self.assertEqual(self.pcts(self.usage(body, 200)), {'h5': 20.0, 'week': 60.0, 'month': 40.0})
        for change in ({'five_hour': [1]}, {'five_hour': 'x'}, {'five_hour': {}}, {'seven_day': 7},
                       {'limits': None}, {'limits': {}}, {'limits': 'x'}, {'limits': ...}, {'limits': [1]},
                       {'limits': [{'type': 'renamed', 'percent': 3}]},
                       {'limits': [dict(model('Fable', 41), scope='Fable')]},
                       {'limits': [dict(model('Fable', 41), scope={'model': 'Fable'})]}):
            with self.subTest(change=change):
                collectors._remote_cache.update(CLEAN)
                self.usage(claude())
                self.log.reset_mock()
                self.assertEqual(self.pcts(self.usage(claude(**change), 200)), {'h5': 20.0, 'week': 60.0, 'month': 40.0})
                self.assertEqual(len(self.logged()), 1)
        self.assertEqual(self.pcts(self.usage(claude(spend='x', extra_usage=[1]), 200))['week'], 60.0)

    def test_one_unreadable_model_keeps_its_own_reading(self):
        self.usage(claude(limits=[model('Opus', 30), model('Fable', 40)]))
        res = self.usage(claude(limits=[model('Opus', 35), model('Fable', 'x')]), 200)
        self.assertEqual((res['month']['label'], res['month']['pct'], res['month']['observed']), ('Fable', 40.0, START))
        self.assertEqual({s['scope']: (s['pct'], s['observed']) for s in res['scoped']},
                         {'opus': (35.0, START + 200), 'fable': (40.0, START)})
        res = self.usage(claude(limits=[model('Opus', 36), model('Fable', None)]), 200)
        self.assertEqual((res['month']['label'], len(res['scoped'])), ('Opus', 1))

    def test_a_limit_without_a_model_name_is_still_shown(self):
        res = self.usage(claude(limits=[dict(model('x', 95), scope=None)]))
        self.assertEqual((res['month']['label'], res['month']['pct']), ('Model', 95.0))

    def test_two_models_of_one_family_keep_their_own_readings(self):
        self.usage(claude(limits=[model('Opus 4', 30), model('Opus 5', 95)]))
        for n, limits in enumerate(([model('Opus 4', 31), model('Opus 5', 'x')], ...)):
            res = self.usage(claude(limits=limits), 200)
            self.assertEqual({s['name']: (s['pct'], s['observed']) for s in res['scoped']},
                             {'opus 4': (31.0, START + 200), 'opus 5': (95.0, START)})

    def test_a_kept_model_limit_has_its_age(self):
        self.usage(claude(limits=[model('Fable', 40), model('Opus', 90)]))
        res = self.usage(claude(limits=...), 5 * 3600)
        rows, _ = widget.rank_limits('claude', {'month': res['month']}, res, self.now * 1000)
        self.assertEqual((rows['month']['label'], rows['month']['note']), ('Opus', 'read 5h ago'))

    def test_an_unreadable_login_file_keeps_the_last_reading(self):
        self.usage(claude())
        login = self.home / '.claude' / '.credentials.json'
        login.write_text('{"claudeAi', encoding='utf-8')
        self.assertEqual(self.pcts(self.usage(claude(), 200)), {'h5': 20.0, 'week': 60.0, 'month': 40.0})
        login.write_text('{}', encoding='utf-8')
        self.assertEqual(self.usage(claude(), 200), {})         # signed out
        login.unlink()
        self.assertEqual((self.usage(claude(), 200), self.asked), ({}, 1))

    def test_an_unreadable_credit_keeps_the_last_one(self):
        res = self.usage(claude(spend={'balance': {'amount_minor': 1250, 'exponent': 2, 'currency': 'USD'}}))
        self.assertEqual(res['credit'], '+$12.50')
        self.assertEqual(self.usage(claude(spend='x'), 200)['credit'], '+$12.50')
        self.assertNotIn('credit', self.usage(claude(), 200))

    def test_it_recovers(self):
        self.usage(claude())
        self.usage({}, 200)
        res = self.usage(claude(five_hour={'utilization': 1.0}), 200)
        self.assertEqual((res['h5']['pct'], res['week']['observed']), (1.0, START + 400))
        self.assertNotIn('note', res['week'])
        self.assertEqual(json.loads(self.snap.read_text('utf-8'))['at'], START + 400)

    def test_a_restart_does_not_make_a_kept_window_look_fresh(self):
        self.usage(claude())
        self.usage(claude(seven_day=...), 7200)
        collectors._remote_cache.update(CLEAN, loaded=False)
        res = self.usage(OSError(), 300)
        self.assertEqual((res['week']['observed'], res['week']['note']), (START, 'read 2h ago'))
        self.assertNotIn('note', res['h5'])

    def test_a_snapshot_file_without_times_still_loads(self):
        row = dict(pct=60.0, reset=None, pool=None)
        self.snap.write_text(json.dumps({'at': START - 7200, 'data': {'week': row, 'credit': '+$1.00'}}), encoding='utf-8')
        collectors._remote_cache.update(CLEAN, loaded=False)
        res = self.usage(claude(seven_day=...))
        self.assertEqual((res['week']['pct'], res['week']['observed'], res['h5']['observed']), (60.0, START - 7200, START))
        self.snap.write_text(json.dumps({'at': START - 60, 'data': {'month': dict(row, period='week', label='Fable')}}),
                             encoding='utf-8')                  # as written before rows had a scope
        collectors._remote_cache.update(CLEAN, loaded=False)
        self.now += 200
        self.assertEqual(self.usage(claude(limits=...))['month']['observed'], START - 60)
        for text in ('[1]', '{"at": 5, "data": [1]}', '{"at": "x", "data": {"week": {}}}', '{'):
            self.snap.write_text(text, encoding='utf-8')
            collectors._remote_cache.update(CLEAN, loaded=False)
            self.assertEqual(self.usage(OSError()), {})


class OwnTimes(Answers):
    """From the collector to the feed, the card and the messages."""

    def setUp(self):
        super().setUp()
        self.ask(collectors.claude_remote_usage, claude(seven_day={'utilization': 96.0,
                                                                   'resets_at': iso(START + 3 * 86400)}))
        self.now += 13 * 3600
        self.raw = {'claude_remote': self.ask(collectors.claude_remote_usage, claude(
            seven_day=..., five_hour={'utilization': 97.0, 'resets_at': iso(self.now + 3600)}))}

    def test_the_feed_has_the_time_of_each_window(self):
        rows = office_bridge.make_snapshot(self.raw, collectors.measured_at())['providers']['claude']['windows']
        self.assertEqual({(r['scope'], r['period']): r['observed'] for r in rows},
                         {('all', 'h5'): self.now * 1000, ('all', 'week'): START * 1000, ('fable', 'week'): self.now * 1000})
        plain = office_bridge.make_snapshot({'claude_remote': {'week': {'pct': 5}}}, {'claude': START})
        self.assertEqual(plain['providers']['claude']['windows'][0]['observed'], START * 1000)

    def app(self):
        """The card's numbers and messages without a window."""
        app = widget.App.__new__(widget.App)
        app.S = widget.load_cfg()
        app.S['services']['claude'].update(mode='auto', enabled=True)
        app.S['told'] = {'claude': {'h5': 0, 'week': 0, 'model-week': 0}}
        app._icon = app._office = None
        app._usage = {}
        for name in ('_refresh', '_sync_cards', '_notify'):
            setattr(app, name, mock.Mock())
        now = datetime.fromtimestamp(self.now, timezone.utc).replace(tzinfo=None)
        with mock.patch.object(widget, 'unow', return_value=now), mock.patch.object(widget, 'save_cfg'), \
                mock.patch.object(widget, 'lnow', lambda tz: now + timedelta(hours=tz)):
            app._apply_events(self.raw)
        return app

    def test_only_the_new_window_counts_and_gives_a_message(self):
        app = self.app()
        use = app._usage['claude']
        self.assertEqual((use['h5']['old'], use['week']['old'], use['week']['pct']), (False, True, 96.0))
        self.assertEqual(use['week']['note'], 'read 13h ago')
        self.assertEqual(sorted(app._pcts('claude')), [40, 97])
        told = app._notify.call_args.args[0]
        self.assertEqual(len(told.splitlines()), 1)
        self.assertIn('97% used', told)

    def test_a_kept_window_after_its_reset_is_no_reading(self):
        self.now = START + 3 * 86400 + 60
        self.raw = {'claude_remote': self.ask(collectors.claude_remote_usage, claude(
            seven_day=..., five_hour={'utilization': 10.0}, limits=[]))}
        app = self.app()
        self.assertTrue(app._usage['claude']['week']['stale'])
        self.assertEqual(app._pcts('claude'), [10])
        app._notify.assert_not_called()

    def test_a_limit_without_a_name_is_not_hidden_by_a_kept_one(self):
        self.raw = {'claude_remote': self.ask(collectors.claude_remote_usage, claude(
            limits=[dict(model('x', 99), scope=None)]), 200)}
        app = self.app()
        third = app._usage['claude']['month']
        self.assertEqual((third['pct'], third['old'], sorted(app._pcts('claude'))), (99.0, False, [40, 60, 99]))
        self.assertIn('Claude Model: 99% used', app._notify.call_args.args[0])

    def feed(self, raw, before=None):
        now = int(self.now * 1000)
        return office_bridge.merge(before or {}, office_bridge.make_snapshot(raw, collectors.measured_at(), now=now), now)

    def test_a_limit_that_is_gone_leaves_the_feed(self):
        ask = lambda body: {'claude_remote': self.ask(collectors.claude_remote_usage, body, 200)}
        full = self.feed(ask(claude()))
        self.assertEqual(len(full['providers']['claude']['windows']), 3)
        rows = self.feed(ask(dict(five_hour=None)), full)['providers']['claude']['windows']
        self.assertEqual({(r['scope'], r['period']) for r in rows}, {('all', 'week'), ('fable', 'week')})
        failed = self.feed({'claude_remote': None}, full)['providers']['claude']
        self.assertEqual((failed['status'], len(failed['windows'])), ('unavailable', 3))
        gone = self.feed(ask(claude(five_hour=None, seven_day=None, limits=[])), full)['providers']['claude']
        self.assertEqual(gone, {'status': 'missing', 'windows': []})

    def test_a_mistral_plan_without_a_budget_leaves_the_feed(self):
        ask = lambda body: {'mistral_remote': self.ask(collectors.mistral_usage, body, 310)}
        full = self.feed(ask({'vibe_budget': {'initial_budget': 10, 'usage_percentage': 97}}))
        self.assertEqual(full['providers']['mistral']['windows'][0]['used'], 97)
        self.assertEqual(self.feed(ask({'vibe_budget': None}), full)['providers']['mistral']['windows'], [])

    def test_an_old_third_row_does_not_hide_a_new_limit(self):
        new, old = dict(period='week', pct=85.0, scope='opus', observed=self.now), START
        third = dict(period='week', pct=96.0, scope='fable', label='Fable', observed=old)
        rows, rest = widget.rank_limits('claude', {'month': third}, {'scoped': [new]}, self.now * 1000)
        self.assertEqual((rows['month']['scope'], rows['month']['observed']), ('opus', self.now * 1000))
        self.assertEqual((rest[0]['scope'], rest[0]['observed']), ('fable', START * 1000))


class Cursor(Answers):
    GOOD = {'billingCycleEnd': (START + 86400) * 1000, 'planUsage': {'totalPercentUsed': 45}}

    def usage(self, body, after=0):
        return self.ask(collectors.cursor_usage, body, after)

    def test_an_unknown_answer_keeps_the_last_one_for_ten_minutes(self):
        self.usage(self.GOOD)
        for body in ({}, [], None, 'secret', {'planUsage': [1]}, {'planUsage': {'totalPercentUsed': True}}):
            with self.subTest(body=body):
                collectors._cursor_cache['retry'] = 0.0
                res = self.usage(body, 70)
                self.assertEqual((res['month']['pct'], res['stale'], res['fetched']), (45, True, START))
        self.assertEqual(len(self.logged()), 1)
        self.assertNotIn('secret', self.logged()[0])
        self.assertEqual(self.usage({}, 600), {})
        self.assertEqual(self.usage(self.GOOD, 600)['fetched'], self.now)

    def test_it_is_not_asked_again_at_every_scan(self):
        self.usage(self.GOOD)
        for _ in range(4):
            self.usage({}, 61)
        self.assertEqual(self.asked, 2)
        collectors.forget()                                     # the Refresh button
        self.assertEqual(self.usage({}, 1)['month']['pct'], 45)
        self.assertEqual(self.asked, 3)
        with mock.patch.object(collectors, '_cursor_token', return_value=('another', 'pro')):
            self.assertEqual(self.usage({}, 1), {})             # another login is asked, and gets no old numbers
        self.assertEqual(self.asked, 4)


class Mistral(Answers):
    GOOD = {'vibe_budget': {'initial_budget': 10, 'usage_percentage': 45}}

    def usage(self, body, after=0):
        return self.ask(collectors.mistral_usage, body, after)

    def test_an_unknown_answer_keeps_the_last_one_for_an_hour(self):
        self.usage(self.GOOD)
        for body in ({}, [], None, 'secret', {'vibe_budget': 'secret'}, {'vibe_budget': {'windows': 5}},
                     {'vibe_budget': {'windows': [{'name': ['secret']}]}},
                     {'vibe_budget': {'initial_budget': 10, 'usage_percentage': 'secret'}}):
            with self.subTest(body=body):
                collectors._mistral_cache['retry'] = 0.0
                self.assertEqual(self.usage(body, 310)['month']['pct'], 45)
        self.assertEqual(len(self.logged()), 1)
        self.assertNotIn('secret', self.logged()[0])
        self.assertEqual(self.usage({}, 1500), {})
        self.assertEqual(self.usage(self.GOOD, 310)['month']['pct'], 45)

    def test_it_is_not_asked_again_at_every_scan(self):
        self.usage(self.GOOD)
        for _ in range(4):
            self.usage({}, 301 if self.asked < 2 else 60)
        self.assertEqual(self.asked, 2)
        collectors.forget()                                     # the Refresh button
        self.assertEqual(self.usage(self.GOOD, 1)['month']['pct'], 45)
        self.assertEqual((self.asked, collectors.measured_at()['mistral']), (3, self.now))

    def test_an_answer_ends_a_block(self):
        for code in (402, 401):
            with self.subTest(code=code):
                collectors._mistral_cache.update(CLEAN)
                self.usage(self.GOOD)
                refused = OSError()
                refused.code = code
                self.assertTrue(self.usage(refused, 310))
                self.assertEqual(self.usage({}, 310), {})
                feed = office_bridge.make_snapshot({'mistral_remote': {}}, collectors.measured_at(), now=int(self.now * 1000))
                self.assertEqual(feed['providers']['mistral']['status'], 'missing')

    def test_a_plan_without_a_budget_is_no_fault(self):
        for body in ({'vibe_budget': None}, {'vibe_budget': {'initial_budget': 0, 'usage_percentage': 0}},
                     {'vibe_budget': {'initial_budget': None, 'windows': [{'name': '5h', 'amount': 0}]}}):
            with self.subTest(body=body):
                collectors._mistral_cache.update(CLEAN)
                self.log.reset_mock()
                self.usage(self.GOOD)
                before = self.asked
                self.assertEqual([self.usage(body, 301 if n == 0 else 60) for n in range(7)], [{}] * 7)
                self.assertEqual(self.asked, before + 2)
                self.assertEqual(self.logged(), ['mistral: the plan has no budget'])


class Codex(Answers):
    """A window that is there but unreadable keeps its reading; one that is null does not exist."""

    def usage(self, primary, after=0):
        self.now += after
        def live():
            return collectors.codex_answer({'rateLimits': {'primary': primary, 'secondary': self.window(40, 10080)}})
        at = datetime.fromtimestamp(self.now, timezone.utc)
        clock = mock.Mock(wraps=datetime, now=lambda tz=None: at)
        with mock.patch.object(collectors, '_codex_live', live), mock.patch.object(collectors, 'datetime', clock), \
                mock.patch.object(collectors, 'codex_rate_limits', return_value=None):
            return collectors.codex_usage()

    def window(self, used, minutes=300, **change):
        return {'usedPercent': used, 'resetsAt': START + 86400, 'windowDurationMins': minutes, **change}

    def test_one_unreadable_window(self):
        for bad, field in ((self.window('secret'), 'used_percent'), (self.window(91, resetsAt=None), 'resets_at')):
            with self.subTest(field=field), mock.patch.dict(collectors._codex_cache, CLEAN):
                self.log.reset_mock()
                first = self.usage(self.window(90))
                for _ in range(2):
                    res = self.usage(bad, 3600)
                    self.assertEqual((res['h5']['pct'], res['h5']['observed'], res['week']['pct']), (90, first['fetched'], 40))
                self.assertEqual(self.logged(), [f'codex answer: primary {field}'])
                now = datetime.fromtimestamp(self.now, timezone.utc).replace(tzinfo=None)
                with mock.patch.object(widget, 'unow', return_value=now):
                    rows, _ = widget._remote_windows('codex', {'codex_rl': res})
                self.assertEqual((rows['h5']['note'], rows['week'].get('note')), ('2h-old snapshot', None))
                feed = office_bridge.make_snapshot({'codex_rl': res}, now=int(self.now * 1000))['providers']['codex']['windows']
                self.assertEqual({r['period']: r['observed'] for r in feed},
                                 {'h5': (self.now - 7200) * 1000, 'week': self.now * 1000})
                self.assertNotIn('h5', self.usage(None, 3600))


class Scan(Answers):
    def test_a_collector_that_raises_is_named_in_the_log(self):
        names = ('codex_usage', 'claude_remote_usage', 'cursor_usage', 'mistral_usage', 'antigravity_usage', 'copilot_usage',
                 'opencode_usage', 'hermes_usage', 'grok_usage', 'keyed_usage')
        with mock.patch.multiple(collectors, **{n: mock.Mock(return_value=None) for n in names}), \
                mock.patch.object(collectors, 'login_gap', return_value=None), \
                mock.patch.object(collectors, 'cursor_usage', side_effect=KeyError('secret')):
            res = collectors.collect_all()
        self.assertEqual((len(set(res) - {"logins"}), res['cursor_remote']), (12, None))
        self.assertEqual(self.logged(), ['cursor_remote failed: KeyError'])


if __name__ == '__main__':
    unittest.main()
