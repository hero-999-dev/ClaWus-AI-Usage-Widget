"""OpenCode and Hermes: their sign-ins, limits and accounts, with made-up files and answers only."""
import json
import os
import sqlite3
import tempfile
import time
import unittest
import urllib.error
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import sandbox
import cli_login
import collectors
import token_usage
import widget

GO = {'usage': {'rolling': {'status': 'ok', 'percent': 12, 'resetsAt': '2030-01-01T05:00:00Z'},
                'weekly': {'status': 'rate-limited', 'percent': 99.6, 'resetsAt': '2030-01-05T00:00:00Z'},
                'monthly': {'status': 'ok', 'percent': 40, 'resetsAt': '2030-02-01T00:00:00Z'}}}


class Plans(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        clean = {k: v for k, v in os.environ.items() if k not in ('XDG_DATA_HOME', 'HERMES_HOME', 'OPENCODE_DB', 'CLAWUS_ACCOUNTS',
                                                                  'CLAWUS_OFF', 'HERMES_DATA_DIR_SUFFIX')}
        for p in (patch.object(collectors, 'HOME', self.home), patch.dict(collectors._PLAN_LOGINS, sandbox.plan_logins),
                  patch.dict(os.environ, {**clean, 'LOCALAPPDATA': str(self.home / 'Local')}, clear=True),
                  patch.dict(collectors._chosen, clear=True), patch.dict(collectors.ACCOUNTS, clear=True),
                  patch.dict(collectors._account_caches, clear=True),
                  *(patch.dict(c, {'at': 0.0, 'ok': 0.0, 'data': None, 'retry': 0.0}, clear=True)
                    for c in (collectors._opencode_cache, collectors._hermes_cache))):
            p.start()
            self.addCleanup(p.stop)

    def opencode(self, folder, login, name='opencode'):
        file = Path(folder) / 'opencode' / 'auth.json'
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps({'anthropic': {'type': 'api', 'key': 'other'}, name: login}), encoding='utf-8')

    def hermes(self, folder, **more):
        Path(folder).mkdir(parents=True, exist_ok=True)
        (Path(folder) / 'auth.json').write_text(json.dumps({'providers': {'nous': {'access_token': 'made-up', **more}}}), encoding='utf-8')

    def asked(self, *answers):
        return patch.object(collectors, '_ask_plan', side_effect=answers)

    def test_both_versions_sign_ins_are_found(self):
        usual = self.home / '.local' / 'share'
        self.assertIsNone(collectors._opencode_login(usual))
        self.opencode(usual, {'type': 'api', 'key': 'one'}, 'opencode-go')
        self.assertEqual(collectors._opencode_login(usual)['token'], 'one')
        with closing(sqlite3.connect(usual / 'opencode' / 'opencode.db')) as db, db:
            db.execute('CREATE TABLE credential(integration_id, active, time_created, value)')
            db.executemany('INSERT INTO credential VALUES(?,?,?,?)', [
                ('opencode', 0, 9, json.dumps({'type': 'key', 'key': 'resting'})),
                ('opencode', 1, 5, json.dumps({'type': 'oauth', 'access': 'two', 'expires': 5000, 'metadata': {'orgID': 'o'}})),
                ('anthropic', 1, 9, json.dumps({'type': 'key', 'key': 'not this'}))])
        found = collectors._opencode_login(usual)
        self.assertEqual((found['token'], found['org'], found['ends']), ('two', 'o', 5))

    def test_limits_of_opencode(self):
        self.opencode(self.home / '.local' / 'share', {'type': 'api', 'key': 'one'})
        with self.asked(GO) as ask:
            out = collectors.opencode_usage()
            self.assertIs(collectors.opencode_usage(), out)       # asked once in five minutes
        self.assertEqual(ask.call_args.args[0], 'https://opencode.ai/zen/go/v1/usage')
        self.assertEqual([out[w]['pct'] for w in ('h5', 'week', 'month')], [12, 100, 40])
        self.assertIsNone(collectors.opencode_limits({'usage': {'rolling': {'percent': True}}}))

    def test_limits_of_hermes(self):
        soon = (time.time() + 3600) * 1000
        rows = [dict(id='day', scope='all', used_bp=2500, resets_at_ms=soon), dict(id='day', scope='all', used_bp=1),
                dict(id='week', scope='other', used_bp=10), dict(id='month', scope='all', used_bp=5000, resets_at_ms=soon * 9),
                dict(id='top_tier', scope='top_tier', used_bp=9000), dict(id='week', scope='all', used_bp=10001), 'odd']
        out = collectors.hermes_limits({'usage_window': {'gauges': rows}})
        self.assertEqual((out['h5']['pct'], out['h5']['label'], out['month'], out['na']),
                         (25, 'Day', {'pct': 50, 'reset': None}, ['week']))
        self.assertEqual((out['scoped'][0]['pct'], out['scoped'][0]['name']), (90, 'Large'))
        self.assertEqual(collectors.hermes_limits({'usage_window': None}), collectors._NO_PLAN)
        self.assertIsNone(collectors.hermes_limits({}))

    def test_a_token_goes_only_to_its_company(self):
        folder = collectors.login_folder('hermes')
        for server in ('https://example.com', 'http://portal.nousresearch.com', 'https://portal.nousresearch.com.example.com',
                       'https://portal.nousresearch.com:8443'):
            self.hermes(folder, portal_base_url=server)
            collectors._hermes_cache.update(at=0.0, data=None)
            with self.asked() as ask:
                self.assertEqual(collectors.hermes_usage(), collectors._NO_PLAN)
            ask.assert_not_called()
        self.assertIsNone(collectors._plan_server({'server': 'https://notopencode.ai'}, 'opencode.ai'))
        self.assertEqual(collectors._plan_server({'server': 'https://eu.opencode.ai/x'}, 'opencode.ai'), 'https://eu.opencode.ai')

    def test_a_token_that_ran_out_is_not_sent(self):
        folder = collectors.login_folder('hermes')
        self.hermes(folder, expires_at='2020-01-01T00:00:00Z')
        with self.asked() as ask:
            self.assertEqual(collectors.hermes_usage()['month']['note'], 'awaiting next reading')
            collectors._hermes_cache.update(ok=time.time() - 7200, data={'h5': {'pct': 5}})
            self.assertEqual(collectors.hermes_usage()['h5']['pct'], 5)
        ask.assert_not_called()
        self.assertIsNone(collectors.login_gap('hermes', {'h5': {'pct': 5}}))

    def test_refused_signed_out_and_without_a_plan(self):
        self.opencode(self.home / '.local' / 'share', {'type': 'api', 'key': 'one'})
        refused = [urllib.error.HTTPError('', code, '', {}, None) for code in (403, 401, 500)]
        with self.asked(*refused), patch.object(collectors, '_dbg') as log:
            self.assertEqual(collectors.opencode_usage(0), collectors._NO_PLAN)
            out = collectors.opencode_usage(0)
            self.assertEqual(out, {'signed_out': True})
            collectors.opencode_usage(0)
        self.assertNotIn('one', str(log.call_args_list))
        with patch.object(collectors, 'program', return_value='x'):
            self.assertEqual(collectors.login_gap('opencode', out), 'login')
        (self.home / '.local' / 'share' / 'opencode' / 'auth.json').unlink()
        self.assertIsNone(collectors.opencode_usage(0))
        with patch.object(collectors, 'program', return_value=None):
            self.assertEqual(collectors.login_gap('opencode', None), 'program')

    def test_accounts_do_not_mix(self):
        one, two = self.home / '.local' / 'share', collectors.new_folder('opencode-2')
        self.assertTrue(two.endswith('.opencode-2'))
        collectors.use_folder('opencode-2', two)
        self.opencode(one, {'type': 'api', 'key': 'one'})
        self.opencode(two, {'type': 'api', 'key': 'two'})
        with patch.object(collectors, '_ask_plan', side_effect=lambda _url, login, **_h: {
                'usage': {'rolling': {'percent': 1 if login['token'] == 'one' else 2}}}):
            self.assertEqual([collectors.opencode_usage(key=k)['h5']['pct'] for k in ('opencode', 'opencode-2')], [1, 2])
        env = collectors.account_environment('opencode-2')
        self.assertEqual((env['XDG_DATA_HOME'], env['XDG_STATE_HOME']), (two, two))
        self.assertNotIn('XDG_DATA_HOME', os.environ)
        self.assertTrue(collectors.folder_taken('opencode-2', ''))
        self.assertEqual(collectors.picked_folder('opencode-2', str(Path(two) / 'opencode')), two)
        state = collectors.login_state()
        self.assertNotEqual(state['opencode'], state['opencode-2'])

    def test_a_chosen_folder_stays_inside_clawus(self):
        other = str(self.home / 'other')
        self.assertTrue(collectors.use_folder('opencode', other))
        self.assertFalse(collectors.use_folder('opencode', other))
        self.assertNotIn('XDG_DATA_HOME', os.environ)
        self.assertEqual(str(collectors.login_folder('opencode')), other)
        self.assertEqual(collectors.account_environment('opencode')['XDG_DATA_HOME'], other)
        self.assertEqual(token_usage.share_accounts()['XDG_DATA_HOME'], other)
        self.assertNotIn('XDG_DATA_HOME', collectors.own_environment())
        collectors.use_folder('opencode', '')
        self.assertIsNone(collectors.account_environment('opencode'))

    def test_every_accounts_tokens_are_counted_unless_switched_off(self):
        two, h2 = self.home / '.opencode-2', self.home / 'h2'
        collectors.use_folder('opencode-2', str(two))
        collectors.use_folder('hermes-2', str(h2))
        for folder in (self.home / '.local' / 'share', two):
            (folder / 'opencode').mkdir(parents=True)
            (folder / 'opencode' / 'opencode.db').touch()
        self.assertEqual(len(token_usage._opencode_files()), 2)
        self.assertIn(h2 / 'state.db', token_usage._hermes_files())
        with patch.dict(os.environ, CLAWUS_OFF='["opencode", "hermes-2"]'):
            self.assertEqual(token_usage._opencode_files(), [two / 'opencode' / 'opencode.db'])
            self.assertNotIn(h2 / 'state.db', token_usage._hermes_files())
        self.assertNotIn('opencode', [service for service, _path in token_usage._folders()])

    def test_hidden_at_first_but_still_counted(self):
        with patch.object(widget, 'HERE', self.home):
            (self.home / 'settings.json').write_text(json.dumps(
                {'schema': widget.SCHEMA, 'computer': widget.this_computer(), 'services': {'claude': {'enabled': False}}}), encoding='utf-8')
            s = widget.load_cfg()
        off = widget.App._switched_off(type('App', (), {'S': s}))
        self.assertEqual([s['services'][k]['enabled'] for k in widget.LATER], [False, False])
        self.assertTrue(all(s['services'][k]['count'] for k in widget.LATER))
        self.assertIn('claude', off)
        self.assertFalse({'opencode', 'hermes'} & set(off))

    def test_rows_and_sign_in(self):
        rows, _meta = widget._remote_windows('hermes', {'hermes_remote': {'h5': dict(pct=5, period='day', label='Day'), 'na': ['week']}})
        self.assertEqual((rows['h5']['label'], rows['week']), ('Day', {'na': True}))
        for name in widget.LATER:
            self.assertIn(name, cli_login.PROGRAMS)
            self.assertIn(name, collectors.SEVERAL)


if __name__ == '__main__':
    unittest.main()
