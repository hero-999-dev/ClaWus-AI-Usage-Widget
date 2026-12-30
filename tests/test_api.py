"""The API costs, with made-up answers and a made-up key ring, and the databases of OpenCode and Hermes."""
import io
import json
import os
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
        self.assertEqual([api_chart.money(None), api_chart.money(-2, 'EUR'), api_chart.money(1, 'CNY'), api_chart.money(1, 'GBP')],
                         ['–', '-€2.00', '¥1.00', 'GBP 1.00'])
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


class Uninstall(unittest.TestCase):
    def test_the_uninstaller_deletes_every_key(self):
        """cmdkey refuses "/delete:name" in quotes and still ends with 0: the quotes belong to the name."""
        script = (Path(__file__).parent.parent / 'installer' / 'ClaWus.nsi').read_text(encoding='utf-8')
        for name in api_usage.PROVIDERS:
            self.assertIn(f'cmdkey.exe" /delete:"ClaWus API {name}"', script)


if __name__ == '__main__':
    unittest.main()
