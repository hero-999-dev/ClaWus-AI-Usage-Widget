"""The API costs, with made-up answers and a made-up key ring, and the databases of OpenCode and Hermes."""
import base64
import io
import json
import os
import re
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
import urllib.error
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import sandbox  # noqa: F401
import api_chart
import api_usage
import collectors
import language
import token_usage
from test_tokens import Home, TODAY

DAY = date(2026, 12, 28)
KEY = 'sk-made-up-0123456789'


class Ring(dict):
    def get_password(self, service, user): return self.get((service, user))
    def set_password(self, service, user, key): self[service, user] = key
    def delete_password(self, service, user): del self[service, user]


class Asked(Home):
    def setUp(self):
        super().setUp()
        self.ring, self.urls, self.answers = Ring(), [], {}
        for what in (patch.object(api_usage, '_ring', lambda: self.ring), patch.object(collectors, '_response', self._answer)):
            what.start()
            self.addCleanup(what.stop)
        self.store = api_usage.Store(self.home / 'clawus-api.json')

    def _answer(self, req, timeout=15):
        self.assertEqual(req.get_method(), 'GET')
        self.urls.append(req)
        url = urlsplit(req.full_url)
        found = self.answers[url.path]
        if callable(found):
            found = found(parse_qs(url.query))
        if isinstance(found, int):
            raise urllib.error.HTTPError(req.full_url, found, KEY, {}, io.BytesIO())
        if isinstance(found, Exception):
            raise found
        return io.BytesIO(json.dumps(found).encode())

    def wait(self, name='openrouter'):
        for _ in range(300):
            if name not in self.store.busy:
                return
            time.sleep(.01)
        self.fail('still busy')

    def router(self, **more):
        self.answers = {'/api/v1/key': {'data': {'usage_daily': 1.5, 'usage_monthly': 20, 'limit': 50, 'limit_remaining': 30, **more}},
                        '/api/v1/credits': 403}


class Providers(Asked):
    def test_claude(self):
        def costs(query):
            self.assertEqual((query['starting_at'], query['ending_at']), (['2026-11-28T00:00:00Z'], ['2026-12-29T00:00:00Z']))
            row = {'starting_at': '2026-12-27T00:00:00Z', 'group': {'model': 'claude-opus-5-6'}, 'cost': {'amount': '1250.500000', 'currency': 'USD'}}
            more = {**row, 'group': {'model': None}, 'cost': {'amount': '49.500000', 'currency': 'USD'}}
            return ({'data': [more], 'has_more': False, 'next_page': None, 'data_refreshed_at': '2026-12-28T04:00:00Z'} if 'page' in query else
                    {'data': [row], 'has_more': True, 'next_page': 'p2', 'data_refreshed_at': '2026-12-28T04:00:00Z'})
        root = '/v1/organizations/analytics/'
        self.answers = {root + 'cost': costs, root + 'usage': {'has_more': False, 'data_refreshed_at': '2026-12-28T03:00:00Z', 'data': [
            {'starting_at': '2026-12-27T00:00:00Z', 'group': {'model': 'claude-opus-5-6'}, 'usage': {
                'uncached_input_tokens': 100, 'cache_creation': {'ephemeral_1h_input_tokens': 5, 'ephemeral_5m_input_tokens': 10},
                'cache_read_input_tokens': 1000, 'output_tokens': 7}}]}}
        found = api_usage.read('claude', KEY, DAY)
        day = found['days']['2026-12-27']
        self.assertAlmostEqual(day['cost'], 13)
        self.assertEqual(day['tokens'], [115, 1000, 7])
        self.assertAlmostEqual(day['models']['claude-opus-5-6'][0], 12.505)
        self.assertEqual(found['until'], datetime(2026, 12, 28, 3, tzinfo=timezone.utc).timestamp())
        self.assertEqual({r.get_header('X-api-key') for r in self.urls}, {KEY})
        self.assertNotIn(KEY, ''.join(r.full_url for r in self.urls))

    def test_openai(self):
        at = int(datetime(2026, 12, 27, tzinfo=timezone.utc).timestamp())
        root = '/v1/organization/'
        self.answers = {root + 'costs': {'data': [{'start_time': at, 'results': [
            {'amount': {'value': 2.5, 'currency': 'usd'}, 'line_item': 'gpt-6.3-astra, input_tokens'},
            {'amount': {'value': '0.5', 'currency': 'usd'}, 'line_item': 'gpt-6.3-astra, output_tokens'}]}], 'has_more': False},
            root + 'usage/completions': {'data': [{'start_time': at, 'results': [
                {'model': 'gpt-6.3-astra', 'input_tokens': 100, 'input_cached_tokens': 40, 'output_tokens': 9}]}], 'has_more': False}}
        self.assertEqual(api_usage.read('openai', KEY, DAY)['days'],
                         {'2026-12-27': {'cost': 3.0, 'tokens': [60, 40, 9], 'models': {'gpt-6.3-astra': [3.0, 69]}}})

    def test_openrouter(self):
        self.router()
        found = api_usage.read('openrouter', KEY, DAY)
        self.assertNotIn('balance', found)
        now = api_usage.month(found, DAY)
        self.assertEqual((now['cost'], now['today'], now['used'], now['limit']), (20, 1.5, 20, 50))
        self.router(is_management_key=True, limit=None)
        self.answers.update({'/api/v1/credits': {'data': {'total_credits': 100, 'total_usage': 25}}, '/api/v1/activity': {'data': [
            {'date': '2026-12-27', 'model': 'z-ai/glm-5-3', 'usage': .25, 'prompt_tokens': 10, 'completion_tokens': 3},
            {'date': '2026-11-01', 'model': 'old', 'usage': 9}]}})
        found = api_usage.read('openrouter', KEY, DAY)
        now = api_usage.month(found, DAY)
        self.assertEqual((now['cost'], now['today'], now['limit'], found['balance']), (.25, None, None, 75))
        self.assertEqual(now['models'], [('glm-5-3', .25, 13)])

    def test_a_balance_is_no_cost(self):
        for name, path, answer, balance in (
                ('kimi', '/v1/users/me/balance', {'code': 0, 'data': {'available_balance': 49.5, 'cash_balance': 3}}, 49.5),
                ('vercel', '/v1/credits', {'balance': '95.50', 'total_used': '4.50'}, 95.5)):
            self.answers = {path: answer}
            found = api_usage.read(name, KEY, DAY)
            self.assertEqual(found, {'days': {}, 'daily': False, 'balance': balance})
            now = api_usage.month({**found, 'budget': 5}, DAY)
            self.assertEqual((now['cost'], now['today'], now['tokens'], now['limit']), (None, None, [None] * 3, None))

    def test_deepseek_with_two_currencies(self):
        both = [{'currency': 'CNY', 'total_balance': '110.00'}, {'currency': 'USD', 'total_balance': '0.00'}]
        self.answers = {'/user/balance': {'is_available': True, 'balance_infos': both}}
        found = api_usage.read('deepseek', KEY, DAY)
        self.assertEqual((found['balance'], found['currency'], found['others']), (110, 'CNY', []))
        both[1]['total_balance'] = '2'
        found = api_usage.read('deepseek', KEY, DAY)
        self.assertEqual((found['balance'], found['currency'], found['others']), (2, 'USD', [(110, 'CNY')]))

    def test_together(self):
        def usage(query):
            day = query['month'][0] + '-28'
            line = {'type': 'usage', 'product_name': 'Serverless Inference - Input Tokens', 'cost': '1.25'}
            return {'currency': 'USD', 'latest_window_end': '2026-12-28T00:00:00Z', 'next_cursor': None if 'after' in query else 'c2',
                    'data': [{'date': day, 'line_items': [line]}, {'date': query['month'][0] + '-02', 'line_items': [line]}]}
        self.answers = {'/v1/billing/usage': usage}
        found = api_usage.read('together', KEY, DAY)
        self.assertEqual({k: v['cost'] for k, v in found['days'].items()}, {'2026-11-28': 2.5, '2026-12-02': 2.5, '2026-12-28': 2.5})
        self.assertEqual(list(found['days']['2026-12-28']['models']), ['Serverless-Inference-Input-Tokens'])
        self.assertEqual(found['until'], datetime(2026, 12, 28, tzinfo=timezone.utc).timestamp())

    def test_xai(self):
        root = '/v1/billing/teams/team-1/'
        self.answers = {'/auth/management-keys/validation': {'scope': 'SCOPE_TEAM', 'scopeId': 'team-1'},
                        root + 'prepaid/balance': {'total': {'val': '-1000'}},
                        root + 'postpaid/invoice/preview': {'effectiveSpendingLimit': '20000', 'billingCycle': {'year': 2026, 'month': 12}, 'coreInvoice': {'lines': [
                            {'description': 'Chat grok-5', 'unitType': 'Prompt text tokens', 'numUnits': '900', 'amount': '250'},
                            {'description': 'Chat grok-5', 'unitType': 'Completion text tokens', 'numUnits': '100', 'amount': '50'}]}}}
        found = api_usage.read('xai', KEY, DAY)
        now = api_usage.month(found, DAY)
        self.assertEqual((now['cost'], now['today'], now['used'], now['limit'], found['balance']), (3, None, 3, 200, 10))
        self.assertEqual(now['models'], [('grok-5', 3, 1000)])
        self.assertIsNone(api_usage.month(found, date(2027, 1, 2))['cost'])
        self.answers['/auth/management-keys/validation'] = {'scope': 'SCOPE_TEAM', 'scopeId': '../other'}
        with self.assertRaises(ValueError):
            api_usage.read('xai', KEY, DAY)

    def test_mistral(self):
        budget = {'included': True, 'usage_percentage': 42.4, 'currency': 'EUR', 'windows': [{'name': 'month', 'amount': None, 'used': None}]}
        self.answers = {'/v1/billing/budget': {'api_budget': budget}}
        found = api_usage.read('mistral', KEY, DAY)
        self.assertEqual(found, {'days': {}, 'daily': False, 'currency': 'EUR', 'percent': 42.4})
        budget['windows'][0].update(amount=50, used=20)
        now = api_usage.month(api_usage.read('mistral', KEY, DAY), DAY)
        self.assertEqual((now['cost'], now['used'], now['limit']), (20, 20, 50))
        budget.update(included=False, windows=[])                    # no budget is not 0 %
        self.assertNotIn('percent', api_usage.read('mistral', KEY, DAY))

    def test_half_a_report_is_none(self):
        self.answers = {'/v1/organizations/analytics/cost': {'data': [], 'has_more': True, 'next_page': 'again'}}
        with self.assertRaises(ValueError):
            api_usage.read('claude', KEY, DAY)
        with self.assertRaises(ValueError):
            api_usage._money('NaN')


class Kept(Asked):
    def test_the_key_goes_only_to_the_ring(self):
        self.router()
        self.store.connect('openrouter', f'  {KEY}\n')
        self.wait()
        [(place, kept)] = self.ring.items()
        self.assertEqual(place, ('ClaWus API openrouter', 'openrouter'))
        self.assertNotIn(KEY, kept)
        self.assertEqual(api_usage.unseal('openrouter', kept), KEY)
        self.assertTrue(self.store.kept('openrouter'))
        self.assertNotIn(KEY, json.dumps(self.store.data))
        self.assertNotIn(KEY, self.store.path.read_text())
        self.assertEqual(api_usage.Store(self.store.path).data, self.store.data)
        self.store.budget('openrouter', 40.0)
        self.assertEqual(api_usage.month(self.store.data['openrouter'])['limit'], 40)
        self.assertTrue(self.store.disconnect('openrouter'))
        self.assertEqual((self.ring, self.store.data), ({}, {}))
        self.assertFalse(self.store.kept('openrouter'))

    def test_a_refused_key_is_not_kept(self):
        for answer, kind in ((401, 'refused'), (500, 'failed'), (OSError(KEY), 'offline'), ({'data': KEY}, 'failed')):
            self.answers = {'/api/v1/key': answer}
            with patch.object(collectors, '_dbg') as log:
                self.store.connect('openrouter', KEY)
                self.wait()
            self.assertEqual((self.store.failed, self.ring, self.store.data), ({'openrouter': kind}, {}, {}))
            self.assertNotIn(KEY, str(log.call_args_list))
        self.urls.clear()
        self.store.connect('openrouter', 'two words that are no key')
        self.assertEqual(self.urls, [])

    def test_old_days_stay_and_a_failure_loses_nothing(self):
        self.router()
        self.ring.set_password('ClaWus API openrouter', 'openrouter', api_usage.seal('openrouter', KEY))
        old = (date.today() - timedelta(days=60)).isoformat()
        gone = (date.today() - timedelta(days=500)).isoformat()
        day = {'cost': 1, 'tokens': [0, 0, 0], 'models': {}}
        self.store.data = {'openrouter': {'days': {old: day, gone: day}, 'at': 0, 'budget': 9, 'floor': 0.0}}
        self.store.refresh()
        self.wait()
        row = self.store.data['openrouter']
        self.assertIn(old, row['days'])
        self.assertNotIn(gone, row['days'])
        self.assertEqual((row['budget'], row['floor']), (9, 0))
        asked = len(self.urls)
        self.store.refresh()                             # not twice in an hour
        self.assertEqual(len(self.urls), asked)
        self.answers = {'/api/v1/key': 500}
        row['at'] = 0
        self.store.asked.clear()
        self.store.refresh()
        self.wait()
        self.assertIs(self.store.data['openrouter'], row)

    def test_disconnected_while_it_was_asked(self):
        self.router()
        first = self.answers['/api/v1/key']

        def late(_query):
            self.store.disconnect('openrouter')
            return first
        self.answers['/api/v1/key'] = late
        self.store.connect('openrouter', KEY)
        time.sleep(.3)
        self.assertEqual((self.ring, self.store.data, self.store.busy), ({}, {}, {}))


class Sealed(unittest.TestCase):
    def test_only_the_same_provider_opens_it(self):
        for key in (KEY, 'k' * 500):
            text = api_usage.seal('openai', key)
            self.assertLessEqual(len(text) * 2, 2560)            # what the Credential Manager takes
            self.assertEqual(api_usage.unseal('openai', text), key)
            for name, wrong in (('claude', text), ('openai', key), ('openai', '')):
                with self.assertRaises(ValueError):
                    api_usage.unseal(name, wrong)

    def test_the_windows_store_leaves_no_copy(self):
        """The real Credential Manager, under a name of its own."""
        name = f'test-{os.getpid()}'
        ring, target = api_usage._ring(), api_usage.RING + name
        self.addCleanup(api_usage.Store._drop, name)
        with patch.dict(api_usage.PROVIDERS, {name: ('Test', lambda *_: {'days': {}}, '')}), tempfile.TemporaryDirectory() as home:
            store = api_usage.Store(Path(home) / 'a.json')
            for key in (KEY, KEY + '-second'):
                store.connect(name, key)
                for _ in range(300):
                    if name not in store.busy:
                        break
                    time.sleep(.01)
                kept = ring._read_credential(target)
                self.assertEqual((api_usage.unseal(name, kept.value), kept['Persist']), (key, 2))       # 2: this computer
                self.assertIsNone(ring._read_credential(f'{name}@{target}'))
            self.assertTrue(store.disconnect(name))
        self.assertFalse(store.kept(name))


class Words(unittest.TestCase):
    def test_money(self):
        self.assertEqual([api_chart.money(x) for x in (0, .001, 1234.5, -2)], ['$0.00', '<$0.01', '$1,234.50', '-$2.00'])
        self.assertEqual([api_chart.money(None), api_chart.money(-2, 'EUR'), api_chart.money(1, 'CNY'), api_chart.money(1, 'PLN')],
                         ['–', '-€2.00', '¥1.00', 'PLN 1.00'])
        for name in api_usage.PROVIDERS:
            self.assertIn(api_usage.PROVIDERS[name][0].split()[0], api_chart.provider_help(name))
        language.use('tr')
        self.addCleanup(language.use, 'en')
        self.assertEqual(api_chart.money(1234.5), '$1.234,50')

    def test_amount(self):
        self.assertEqual([api_chart.amount(x) for x in ('', ' 50 ', '12,50', '$3.5', '0')], [None, 50, 12.5, 3.5, None])
        for wrong in ('abc', '-1', '1e9', '1.234,50'):
            with self.assertRaises(ValueError):
                api_chart.amount(wrong)


class Late(unittest.TestCase):
    """Readings that are behind: what is not told yet is never shown as nothing."""
    NEW = date(2027, 1, 1)
    at = staticmethod(lambda *when: datetime(*when, tzinfo=timezone.utc).timestamp())
    cost = staticmethod(lambda cost, **by: {'cost': cost, 'tokens': [1, 2, 3], 'models': {}, **({'by': by} if by else {})})

    def brief(self, row, day=None):
        now = self.at(*(day or self.NEW).timetuple()[:3], 4)
        class Now(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(now, tz)
        with patch.object(api_usage, 'datetime', Now):
            return api_chart.brief(row)

    def test_costs_that_are_not_told_yet(self):
        row = {'days': {'2026-12-31': self.cost(12.75)}, 'at': self.at(2027, 1, 1, 4), 'until': self.at(2027, 1, 1), 'budget': 50}
        new = api_usage.month(row, self.NEW)
        self.assertEqual((new['cost'], new['today'], new['tokens'], api_usage.used(row, self.NEW)), (None, None, [None] * 3, None))
        said = self.brief(row)
        self.assertEqual((said['what'], said['total'], said['today'], said['used']), ('This month', '–', 'Today: –', None))
        row['days']['2027-01-01'] = self.cost(0.0)                       # told, and nothing
        said = self.brief(row)
        self.assertEqual((said['total'], said['today'], said['used']), ('$0.00', 'Today: $0.00', 0))
        del row['days']['2027-01-01']
        row['until'] = self.at(2027, 1, 3)                               # days without costs are left out
        self.assertEqual(api_usage.month(row, date(2027, 1, 3))['cost'], 0)
        self.assertEqual([api_usage.told(row, date(2027, 1, n)) for n in (1, 2, 3)], [True, True, False])

    def test_a_limit_of_last_month_is_not_this_months(self):
        row = {'days': {}, 'daily': False, 'month': ['2026-12', 94.0], 'limit': 100, 'left': 6, 'at': self.at(2026, 12, 31, 23)}
        self.assertEqual(api_usage.used(row, date(2026, 12, 31)), 94)
        self.assertIsNone(api_usage.used(row, self.NEW))
        said = self.brief(row)
        self.assertEqual((said['total'], said['limit'], said['used']), ('–', '', None))
        row = {'days': {}, 'daily': False, 'percent': 94.0, 'at': self.at(2026, 12, 31, 23)}
        self.assertEqual((api_usage.used(row, date(2026, 12, 31)), api_usage.used(row, self.NEW)), (94, None))

    def test_a_limit_lasts_as_long_as_the_provider_says(self):
        row = {'days': {}, 'limit': 10, 'left': 1, 'at': self.at(2026, 12, 31, 12)}              # a Thursday
        for reset, same, over in (('daily', (2026, 12, 31), (2027, 1, 1)), ('weekly', (2027, 1, 3), (2027, 1, 4)),
                                  ('monthly', (2026, 12, 31), (2027, 1, 1))):
            row['reset'] = reset
            self.assertEqual([api_usage.used(row, date(*day)) for day in (same, over)], [90, None], reset)
        row['reset'] = None                                              # never starts afresh
        self.assertEqual(api_usage.used(row, date(2027, 6, 1)), 90)

    def test_a_breakdown_that_is_behind_says_so(self):
        row = {'days': {'2027-01-01': self.cost(10.0, person={'a': 10.0}), '2027-01-02': self.cost(20.0)}, 'names': {'a': 'Ada'}}
        self.assertEqual(api_usage.split(row, '2027-01', 'person'), [('Ada', 10.0, 0), (None, 20.0, 0)])
        self.assertEqual(api_usage.split(row, '2027-01', 'key'), [])     # told about nobody: no list

    def test_a_low_balance_is_named(self):
        row = {'days': {}, 'daily': False, 'balance': 3.0, 'floor': 5, 'at': self.at(2027, 1, 1, 3)}
        self.assertEqual((self.brief(row)['what'], self.brief({**row, 'balance': 6.0})['what']), ('Low balance', 'Balance'))
        row = {**row, 'daily': True, 'days': {'2027-01-01': self.cost(1.0)}}
        self.assertEqual(self.brief(row)['limit'], 'Low balance: $3.00')


class Agents(Home):
    def database(self, name, *lines):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
        for sql, *rows in lines:
            db.executemany(sql, rows) if rows else db.execute(sql)
        db.commit()
        db.close()

    def today(self, service):
        self.store = token_usage.Counter(self.home / 't.db')
        self.store.read()
        self.store.read()                                # nothing counts twice
        return self.store.days.get(TODAY, {}).get(service), self.store.models.get(TODAY, {}).get(service)

    def test_opencode(self):
        now = int(time.time() * 1000)
        use = {'input': 10, 'output': 5, 'reasoning': 2, 'cache': {'read': 100, 'write': 3}}
        new = json.dumps({'model': {'id': 'claude-x-1', 'providerID': 'anthropic'}, 'tokens': use, 'cost': 1})
        old = json.dumps({'role': 'assistant', 'modelID': 'claude-x-1', 'tokens': use})
        self.database('.local/share/opencode/opencode.db',
                      ('CREATE TABLE session_v2(id, fork_session_id, time_created)',),
                      ('CREATE TABLE session_message(id, session_id, type, time_created, data)',),
                      ('CREATE TABLE message(id, time_created, data)',),
                      ('INSERT INTO session_v2 VALUES(?,?,?)', ('s', None, now - 9), ('fork', 's', now)),
                      ('INSERT INTO session_message VALUES(?,?,?,?,?)', ('a', 's', 'assistant', now - 5, new),
                       ('copy', 'fork', 'assistant', now - 5, new), ('b', 'fork', 'assistant', now, new),
                       ('u', 's', 'user', now, '{}'), ('odd', 's', 'assistant', now, 'not json')),
                      ('INSERT INTO message VALUES(?,?,?)', ('a', now - 5, old), ('c', now - 5, old)))
        self.assertEqual(self.today('opencode'), ((39, 300, 21), {'claude-x-1': 60}))

    def test_opencode_before_its_second_version(self):
        self.database('.local/share/opencode/opencode.db', ('CREATE TABLE message(id, time_created, data)',),
                      ('INSERT INTO message VALUES(?,?,?)', ('c', int(time.time() * 1000), json.dumps(
                          {'role': 'assistant', 'modelID': 'm-1', 'tokens': {'input': 1, 'output': 2}}))))
        self.assertEqual(self.today('opencode'), ((1, 0, 2), {'m-1': 3}))

    def test_hermes(self):
        now = time.time()
        usage = 'session_id, model, billing_provider, billing_base_url, billing_mode, task, first_seen, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens'
        whole = 'id, model, started_at, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens'
        self.database('AppData/Local/hermes/state.db', (f'CREATE TABLE session_model_usage({usage})',), (f'CREATE TABLE sessions({whole})',),
                      ('INSERT INTO session_model_usage VALUES(?,?,?,?,?,?,?,?,?,?,?)', ('s', 'x/m-1', 'p', None, 'api', None, now, 10, 5, 100, 1),
                       ('s', 'x/m-2', 'p', None, 'api', None, now, 1, 1, 0, 0)),
                      ('INSERT INTO sessions VALUES(?,?,?,?,?,?,?)', ('s', 'm-1', now, 11, 6, 100, 1), ('older', 'm-1', now, 4, 4, 0, 0)))
        self.database('AppData/Local/hermes/profiles/work/state.db', (f'CREATE TABLE sessions({whole})',),
                      ('INSERT INTO sessions VALUES(?,?,?,?,?,?,?)', ('w', 'm-3', now, 2, 2, 0, 0)))
        self.assertEqual(self.today('hermes'), ((18, 100, 12), {'m-1': 24, 'm-2': 2, 'm-3': 4}))


class Locked(Asked):
    ROW = {'claude': {'days': {'2026-12-30': {'cost': 4}}, 'names': {'u1': 'Ada Example'}, 'budget': 150}}

    def test_the_costs_and_names_are_encrypted_in_the_file(self):
        self.store.data = json.loads(json.dumps(self.ROW))
        self.store._save()
        text = self.store.path.read_text(encoding='utf-8')
        self.assertEqual(list(json.loads(text)), ['locked'])
        for word in ('Ada', 'claude', 'budget', '2026'):
            self.assertNotIn(word, text)
            self.assertNotIn(word.encode(), base64.b64decode(json.loads(text)['locked']))
        self.assertEqual(api_usage.Store(self.store.path).data, self.ROW)

    def test_a_plain_file_of_an_older_version_is_read_and_encrypted_at_once(self):
        self.store.path.write_text(json.dumps(self.ROW), encoding='utf-8')
        self.assertEqual(api_usage.Store(self.store.path).data, self.ROW)
        self.assertNotIn('Ada', self.store.path.read_text(encoding='utf-8'))
        self.assertEqual(api_usage.Store(self.store.path).data, self.ROW)
        self.assertEqual([p.name for p in self.home.glob('clawus-api*')], ['clawus-api.json'])

    def test_a_file_that_cannot_be_opened_gives_nothing_and_a_failed_encryption_writes_nothing(self):
        for text in ('{"locked": "bm90IGl0"}', '{"locked": 5}', '[]', '5', 'null', '{'):
            self.store.path.write_text(text, encoding='utf-8')
            self.assertEqual(api_usage.Store(self.store.path).data, {}, text)
        self.store.path.unlink(missing_ok=True)
        self.store.data = self.ROW
        with patch.object(api_usage, '_crypt', side_effect=ValueError('CryptProtectData')):
            self.store._save()
        self.assertEqual(list(self.home.glob('clawus-api*')), [])


class Organizations(Asked):
    @staticmethod
    def _listed(**names):
        return {'data': [{'id': k, 'name': v} for k, v in names.items()], 'has_more': False}

    def _claude(self, day='2026-12-27', names=True):
        def costs(query):
            row = {'starting_at': day + 'T00:00:00Z'}
            if 'workspace_id' not in query['group_by[]']:
                return {'has_more': False, 'data': [{**row, 'group': {'model': 'm'}, 'cost': {'amount': '1000'}}]}
            who = lambda space, key, actor, cents: {**row, 'group': {'workspace_id': space, 'api_key_id': key, 'actor': actor}, 'cost': {'amount': cents}}
            return {'has_more': False, 'data': [
                who('w1', 'k1', {'type': 'user_actor', 'user_id': 'u1', 'name': 'Ada', 'email_address': 'ada@example.com'}, '600'),
                who('w1', 'k2', {'type': 'api_actor', 'api_key_id': 'k2'}, '300'), who(None, None, None, '100')]}
        root = '/v1/organizations/'
        self.answers = {root + 'analytics/cost': costs, root + 'analytics/usage': {'data': [], 'has_more': False},
                        root + 'workspaces': self._listed(w1='Shop') if names else 403,
                        root + 'api_keys': self._listed(k1='Laptop', k2='Server') if names else 403}

    def test_claude_tells_who_spent_it(self):
        self._claude()
        row = api_usage.read('claude', KEY, DAY)
        self.assertEqual(api_usage.split(row, '2026-12', 'workspace'), [('Shop', 9, 0), ('', 1, 0)])
        self.assertEqual(api_usage.split(row, '2026-12', 'key'), [('Laptop', 6, 0), ('Server', 3, 0), ('', 1, 0)])
        self.assertEqual(api_usage.split(row, '2026-12', 'person'), [('Ada', 6, 0), ('Server', 3, 0), ('', 1, 0)])
        self.assertEqual(api_usage.split(row, '2026-11', 'person'), [])
        self._claude(names=False)                            # the costs do not depend on the names
        row = api_usage.read('claude', KEY, DAY)
        self.assertEqual(api_usage.split(row, '2026-12', 'workspace')[0], ('w1', 9, 0))
        self.assertEqual(row['days']['2026-12-27']['cost'], 10)

    def test_openai_tells_who_spent_it(self):
        at = int(datetime(2026, 12, 27, tzinfo=timezone.utc).timestamp())
        root = '/v1/organization/'

        def costs(query):
            amount = {'amount': {'value': 4, 'currency': 'usd'}}
            self.assertFalse({'user_id', 'project_id'} <= set(query['group_by']))
            one = ({'line_item': 'gpt, input'} if 'line_item' in query['group_by'] else {'user_id': 'user-1'} if 'user_id' in query['group_by']
                   else {'project_id': 'proj_1', 'api_key_id': 'key_1'})
            return {'has_more': False, 'data': [{'start_time': at, 'results': [{**amount, **one}]}]}
        self.answers = {root + 'costs': costs, root + 'usage/completions': {'data': [], 'has_more': False}, root + 'projects': self._listed(proj_1='Web'),
                        root + 'users': {'data': [{'id': 'user-1', 'name': None, 'email': 'ada@example.com'}], 'has_more': False},
                        root + 'projects/proj_1/api_keys': self._listed(key_1='Backend')}
        row = api_usage.read('openai', KEY, DAY)
        self.assertEqual([api_usage.split(row, '2026-12', k) for k in ('workspace', 'key', 'person')],
                         [[('Web', 4, 0)], [('Backend', 4, 0)], [('ada@example.com', 4, 0)]])

    def test_a_wrong_key_and_missing_rights_are_told_apart(self):
        for code, kind in ((401, 'refused'), (403, 'denied')):
            self.answers = {'/api/v1/key': code}
            self.store.connect('openrouter', KEY)
            self.wait()
            self.assertEqual((self.store.failed, self.store.data, self.ring), ({'openrouter': kind}, {}, {}))

    def test_two_organizations_of_one_provider(self):
        self.router()
        self.store.connect('openrouter', KEY)
        self.wait()
        second = self.store.free('openrouter')
        self.assertEqual(second, 'openrouter-2')
        self.assertEqual(api_usage.title(second), 'OpenRouter 2')
        self.store.connect(second, KEY + '-b', '  the   customer with a long name ')
        self.wait(second)
        self.assertEqual(api_usage.title(second, self.store.data[second], True), 'OpenRouter API (the customer wit)')
        self.store.rename('openrouter', 'the customer wit')
        labels = [row['label'] for row in self.store.data.values()]
        self.assertEqual(len(set(labels)), 2)
        self.assertLessEqual(max(map(len, labels)), 16)
        self.store.budget(second, 7)
        self.store.asked.clear()
        self.store.refresh(True)
        self.wait()
        self.wait(second)
        self.assertEqual((self.store.data[second]['label'], self.store.data[second]['budget'], self.store.data['openrouter'].get('budget')),
                         (labels[1], 7, None))
        again = api_usage.Store(self.store.path) if hasattr(self.store, 'path') else self.store
        self.assertEqual(set(again.data), {'openrouter', second})
        self.store.disconnect('openrouter')
        self.assertEqual((set(self.store.data), len(self.ring)), ({second}, 1))
        self.assertEqual(self.store.free(second), 'openrouter')
        for i in range(3, 6):
            self.store.data[f'openrouter-{i}'] = {'days': {}}
        self.store.data['openrouter'] = {'days': {}}
        self.assertIsNone(self.store.free('openrouter'))

    def test_a_month_of_the_past(self):
        today = datetime.now(timezone.utc).date()
        self._claude(today.isoformat())
        self.store.connect('claude', KEY)
        self.wait('claude')
        row = self.store.data['claude']
        months = api_usage.months('claude', row)
        self.assertNotIn(today.isoformat()[:7], months)
        self.assertEqual(months, sorted(months, reverse=True))
        self.assertGreaterEqual(min(months, default='2026-01'), '2026-01')
        old = (today.replace(day=1) - timedelta(days=62)).isoformat()[:7]
        if old not in months:
            self.skipTest('the year is too young')
        at, self.urls[:] = row['at'], []
        self._claude(old + '-05')
        self.store.older('claude', old)
        self.wait('claude')
        self.assertIn(f'starting_at={old}-01', self.urls[0].full_url)
        row = self.store.data['claude']
        now = api_usage.month(row, api_usage._span(old)[1], True)
        self.assertEqual((now['cost'], row['at'], api_usage.split(row, old, 'person')[0][0]), (10, at, 'Ada'))
        self.assertEqual(row['days'][today.isoformat()]['cost'], 10)
        self.urls.clear()
        self.store.older('claude', old)                      # it does not change any more
        self.assertEqual((self.urls, self.store.busy), ([], {}))
        other = next(k for k in months if k != old)
        self.answers['/v1/organizations/analytics/cost'] = 403
        self.store.older('claude', other)
        self.wait('claude')
        self.assertEqual((self.store.missed, self.store.failed), ({('claude', other): 'denied'}, {}))
        self.assertNotIn(KEY, json.dumps(self.store.data))

    def test_the_limit_is_not_that_of_a_past_month(self):
        row = {'days': {'2026-11-03': {'cost': 5, 'tokens': [0, 0, 0], 'models': {}}}, 'months': {'2026-10': 8}, 'limit': 50, 'used': 3}
        self.assertEqual(api_usage.months('openrouter', row, DAY), ['2026-11', '2026-10'])
        now = api_usage.month(row, date(2026, 11, 30), True)
        self.assertEqual((now['cost'], now['limit']), (5, None))
        self.assertEqual(api_usage.month(row, date(2026, 10, 31), True)['cost'], 8)
        self.assertEqual(api_usage.months('claude', {'days': {}}, date(2027, 1, 5))[-1], '2026-02')


class Uninstall(unittest.TestCase):
    def test_the_uninstaller_deletes_every_key(self):
        """cmdkey refuses "/delete:name" in quotes and still ends with 0: the quotes belong to the name."""
        script = (Path(__file__).parent.parent / 'installer' / 'ClaWus.nsi').read_text(encoding='utf-8')
        self.assertIn('cmdkey.exe" /delete:"ClaWus API ${NAME}"', script)
        ends = re.findall(r'!insertmacro ForgetKey "\$\{NAME\}(.*?)"', script)
        names = re.findall(r'!insertmacro ForgetKeys (\w+)', script)
        self.assertEqual(sorted(name + end for name in names for end in ends), sorted(api_usage.NAMES))


if __name__ == '__main__':
    unittest.main()
