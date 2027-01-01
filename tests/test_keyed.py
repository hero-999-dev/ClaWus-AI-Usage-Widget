"""Grok, GLM, Kimi Code, MiniMax and Poe: their answers, keys and accounts, with made-up data only."""
import json
import os
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import sandbox
import api_chart
import api_usage
import collectors
import language
import plan_answers as plans
import widget

SOON = (time.time() + 3600) * 1000


def refused(code):
    return urllib.error.HTTPError('https://example.invalid', code, 'no', {}, None)


class Answers(unittest.TestCase):
    def test_grok(self):
        said = {'status': 'ok', 'plan': 'Pro', 'period': 'monthly', 'usedPercent': 20.5, 'resetsAt': '2030-01-04T20:49:44Z'}
        out = plans.grok(said)
        self.assertEqual((out['month']['pct'], out['na'], out['plan']), (20.5, ['h5', 'week'], 'Pro'))
        self.assertEqual(plans.grok(dict(said, period='weekly'))['week']['pct'], 20.5)
        for bad in (None, {}, dict(said, usedPercent=None), dict(said, period='hourly'), dict(said, status='error')):
            self.assertIsNone(plans.grok(bad))

    def glm(self, *limits, **more):
        return plans.glm({'success': True, 'code': 200, 'data': dict(more, limits=list(limits))})

    def test_glm(self):
        five = {'type': 'TOKENS_LIMIT', 'unit': 3, 'number': 5, 'percentage': 12, 'nextResetTime': SOON}
        week = {'type': 'TOKENS_LIMIT', 'unit': 6, 'number': 1, 'percentage': 30, 'usage': 1000, 'currentValue': 305}
        tools = {'type': 'TIME_LIMIT', 'unit': 5, 'number': 1, 'percentage': 5, 'usage': 100, 'currentValue': 5}
        out = self.glm(five, week, tools, level='pro')
        self.assertEqual((out['h5']['pct'], out['week']['pct'], out['month']['count'], out['month']['label']), (12, 30.5, (5, 100), 'MCP'))
        self.assertEqual((out['na'], out['plan']), ([], 'pro'))
        self.assertEqual(self.glm(five)['na'], ['week', 'month'])
        self.assertIsNone(self.glm(dict(five, nextResetTime=SOON + 86_400_000))['h5']['reset'])     # no reset of five hours
        self.assertIsNone(self.glm())                                                             # unknown, not 0 %
        self.assertIsNone(self.glm(dict(five, type='NEW_LIMIT')))
        self.assertIs(plans.glm({'success': False, 'code': 401}), plans.SIGNED_OUT)
        self.assertIs(plans.glm({'success': False, 'code': 500, 'msg': 'No coding plan found'}), plans.NO_PLAN)
        self.assertIsNone(plans.glm({'success': False, 'code': 500, 'msg': 'busy'}))

    def test_both_forms_of_kimi(self):
        new = plans.kimi({'usages': {'limit_5h': {'used_ratio': .25, 'reset_time': SOON}, 'limit_7d': {'used_ratio': 0},
                                     'limit_month_code': {'used_ratio': .5}},
                          'user': {'membership': {'level': 'LEVEL_BASIC'}}})
        self.assertEqual([new[w]['pct'] for w in ('h5', 'week', 'month')], [25, 0, 50])
        self.assertEqual((new['plan'], new['month']['label']), ('Moderato', 'Code'))
        old = plans.kimi({'usage': {'limit': '200', 'remaining': '150'},
                          'limits': [{'window': {'duration': 300, 'timeUnit': 'TIME_UNIT_MINUTE'}, 'detail': {'limit': 10, 'used': 1}}]})
        self.assertEqual((old['h5']['pct'], old['week']['pct'], old['na']), (10, 25, ['month']))
        for bad in (None, {}, {'usages': {}}, {'usage': {'limit': 0}}):
            self.assertIsNone(plans.kimi(bad))

    def mini(self, *rows):
        return plans.minimax({'base_resp': {'status_code': 0}, 'model_remains': list(rows)})

    def test_minimax(self):
        row = {'model_name': 'general', 'current_interval_used_percent': '8%', 'end_time': SOON, 'current_weekly_remaining_percent': 70}
        video = {'model_name': 'video', 'current_interval_used_percent': 99}
        out = self.mini(video, row)
        self.assertEqual((out['h5']['pct'], out['week']['pct'], out['na']), (8, 30, ['month']))
        counts = self.mini({'model_name': 'MiniMax-M2', 'current_interval_total_count': 100, 'current_interval_usage_count': 90})
        self.assertEqual(counts['h5']['pct'], 10)                          # the count is what is left
        free = self.mini(dict(row, current_weekly_remaining_percent=100, current_weekly_status=3))
        self.assertEqual(free['week']['note'], 'unlimited')
        self.assertIsNone(self.mini(video))
        self.assertIs(plans.minimax({'base_resp': {'status_code': 1004}}), plans.SIGNED_OUT)


class Keyed(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home, self.keys = Path(folder.name), {}
        fresh = {'at': 0.0, 'ok': 0.0, 'data': None, 'retry': 0.0}
        for p in (patch.object(collectors, 'HOME', self.home), patch.object(collectors, '_own_key', self.keys.get),
                  patch.dict(os.environ), patch.dict(collectors.ACCOUNTS, clear=True), patch.dict(collectors._account_caches, clear=True),
                  *(patch.dict(c, fresh, clear=True) for c in (collectors._grok_cache, *collectors._keyed_caches.values()))):
            p.start()
            self.addCleanup(p.stop)
        for name in ('GROK_HOME', 'GROK_AUTH', 'GROK_AUTH_PATH', 'XAI_API_KEY'):
            os.environ.pop(name, None)

    def asked(self, *answers):
        return patch.object(collectors, '_ask_plan', side_effect=answers)

    def test_no_key_asks_nobody(self):
        with self.asked() as ask:
            for k in collectors.KEYED:
                self.assertIsNone(collectors.keyed_usage(key=k))
                self.assertEqual(collectors.login_gap(k, None), 'login')
            ask.assert_not_called()

    def test_each_key_goes_to_its_own_company(self):
        self.keys.update(glm='g', kimi='k', minimax='m', **{'kimi-2': 'k2'})
        hosts = {'glm': 'https://api.z.ai/', 'kimi': 'https://api.kimi.com/', 'minimax': 'https://api.minimax.io/',
                 'kimi-2': 'https://api.kimi.com/'}
        for k, host in hosts.items():
            with self.asked({}, {}) as ask:
                collectors.keyed_usage(key=k)
                for call in ask.call_args_list:
                    self.assertTrue(call.args[0].startswith(host))
                    self.assertEqual(call.args[1]['token'], self.keys[k])

    def test_refused_kept_and_waiting(self):
        self.keys['kimi'] = 'k'
        good = {'usages': {'limit_5h': {'used_ratio': .2}}}
        with self.asked(good, OSError('offline')) as ask:
            self.assertEqual(collectors.keyed_usage(key='kimi')['h5']['pct'], 20)
            collectors.keyed_usage(key='kimi')
            self.assertEqual(ask.call_count, 1)
            collectors._keyed_caches['kimi']['at'] = 0
            self.assertEqual(collectors.keyed_usage(key='kimi')['h5']['pct'], 20)        # the last answer stays
            collectors.keyed_usage(key='kimi')
            self.assertEqual(ask.call_count, 2)                                         # and nobody is asked at once again
        collectors.forget(['kimi'])
        with self.asked(refused(401)):
            out = collectors.keyed_usage(key='kimi')
        self.assertEqual(collectors.login_gap('kimi', out), 'login')

    def test_older_address_of_minimax(self):
        self.keys['minimax'] = 'm'
        good = {'base_resp': {'status_code': 0}, 'model_remains': [{'model_name': 'general', 'current_interval_used_percent': 7}]}
        for first in (refused(404), {'base_resp': {'status_code': 1004}}):
            collectors.forget(['minimax'])
            with self.asked(first, good):
                self.assertEqual(collectors.keyed_usage(key='minimax')['h5']['pct'], 7)

    def test_grok_and_its_accounts(self):
        said = json.dumps({'status': 'ok', 'period': 'weekly', 'usedPercent': 3}).encode()
        collectors.ACCOUNTS['grok-2'] = str(self.home / 'two')
        os.environ['XAI_API_KEY'] = 'made-up'
        with patch.object(collectors, 'program', return_value=str(self.home / 'grok.exe')), \
                patch.object(collectors, '_grok_live', sandbox.grok_live), \
                patch.object(collectors, '_run', return_value=(said, 0)) as run:
            self.assertTrue(collectors.grok_usage(key='grok-2')['signed_out'])
            run.assert_not_called()
            (self.home / 'two').mkdir()
            (self.home / 'two' / 'auth.json').write_text('{"a": {"key": "made-up"}}', encoding='utf-8')
            collectors.forget(['grok-2'])
            self.assertEqual(collectors.grok_usage(key='grok-2')['week']['pct'], 3)
            env = run.call_args.args[3]
            self.assertEqual(env['GROK_HOME'], str(self.home / 'two'))
            self.assertNotIn('XAI_API_KEY', env)
            run.return_value = b'', 1
            collectors._account_caches['grok-2']['at'] = 0
            self.assertEqual(collectors.grok_usage(key='grok-2')['week']['pct'], 3)

    def test_points_of_poe(self):
        with patch.object(api_usage, '_get', return_value={'current_point_balance': 1234567}):
            row = api_usage.read('poe', 'made-up')
        self.assertEqual(row['balance'], 1234567)
        self.assertIsNone(api_usage.low(row))                              # no warning unless asked for
        self.assertTrue(api_usage.low(dict(row, floor=2_000_000)))
        with patch.object(language, 'current', 'en'):
            self.assertEqual(api_chart.money(1234567, api_usage.POINTS), '1,234,567 points')
        with patch.object(api_usage, '_get', return_value={}), self.assertRaises(Exception):
            api_usage.read('poe', 'made-up')

    def test_hidden_until_added(self):
        (widget.HERE / 'settings.json').write_text(json.dumps(
            {'schema': widget.SCHEMA, 'computer': widget.this_computer(), 'services': {'claude': {'enabled': True}}}), encoding='utf-8')
        self.addCleanup((widget.HERE / 'settings.json').unlink, True)
        services = widget.load_cfg()['services']
        for k in widget.NEWER:
            self.assertFalse(services[k]['enabled'])
            self.assertNotIn('count', services[k])


if __name__ == '__main__':
    unittest.main()
