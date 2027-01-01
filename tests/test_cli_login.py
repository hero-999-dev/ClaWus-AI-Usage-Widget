"""Sign-in through a service's own program: when a card asks for it, and what the button starts."""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
import sandbox  # noqa: F401,E402
import cli_login  # noqa: E402
import collectors  # noqa: E402
import widget  # noqa: E402


class Gap(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(dir=widget.HERE))
        for p in (patch.object(collectors, 'HOME', self.home), patch.dict('os.environ', {'CODEX_HOME': str(self.home)}),
                  patch.object(collectors, 'program', side_effect=lambda name: self.binary)):
            p.start()
            self.addCleanup(p.stop)
        self.binary = 'x.exe'

    def test_claude(self):
        gap = lambda data=None: collectors.login_gap('claude', data)
        self.assertEqual(gap(), 'login')
        self.binary = None
        self.assertEqual(gap(), 'program')
        self.assertIsNone(gap({'h5': {'pct': 1}}))
        (self.home / '.claude').mkdir()
        file = self.home / '.claude' / '.credentials.json'
        file.write_text('{"claudeAi')                                        # half-written
        self.assertIsNone(gap())
        file.write_text(json.dumps({'claudeAiOauth': {'accessToken': 'made-up'}}))
        self.assertIsNone(gap())                                             # signed in, it only did not answer

    def test_a_claude_sign_in_that_ended(self):
        (self.home / '.claude').mkdir()
        file, hour, held = self.home / '.claude' / '.credentials.json', 3600_000, {'h5': {'pct': 1}}
        now = time.time() * 1000
        for refusals, more, want in (
                (0, {'refreshToken': None}, None),                           # nobody refused it
                (1, {'refreshToken': None}, 'login'),
                (1, {'refreshTokenExpiresAt': now - hour}, 'login'),
                (3, {'expiresAt': now - hour}, None),                        # Claude Code renews it when it is used
                (1, {'expiresAt': now + hour}, None),
                (2, {'expiresAt': now + hour}, 'login')):
            login = {'accessToken': 'made-up', 'refreshToken': 'made-up', 'refreshTokenExpiresAt': now + 9 * hour, **more}
            file.write_text(json.dumps({'claudeAiOauth': login}))
            with self.subTest(refusals=refusals, more=more), patch.object(collectors, '_dbg'), \
                    patch.dict(collectors._remote_cache, {'at': 0.0, 'data': held, 'ok': 0.0, 'retry': 0.0, 'loaded': True, 'refused': None}):
                for _ in range(refusals):
                    error = urllib.error.HTTPError('u', 401, 'Unauthorized', {}, None)
                    with patch.object(collectors, '_urlopen', side_effect=error):
                        collectors.claude_remote_usage(max_age=0)
                    collectors._remote_cache['retry'] = 0.0
                self.assertEqual(collectors.login_gap('claude', held), want)
                self.assertNotIn('made-up', str(collectors._remote_cache))
                login['accessToken'] = 'another'                             # signed in again
                file.write_text(json.dumps({'claudeAiOauth': login}))
                self.assertIsNone(collectors.login_gap('claude', held))

    def test_codex(self):
        gap = lambda data=None: collectors.login_gap('codex', data)
        self.assertEqual(gap(), 'login')
        self.assertEqual(gap({'week': {'pct': 5}}), 'login')                 # only an old session file
        self.assertIsNone(gap({'source': 'service'}))
        for stored in ({'OPENAI_API_KEY': 'made-up', 'tokens': None}, {'tokens': {'account_id': 'made-up'}}):
            (self.home / 'auth.json').write_text(json.dumps(stored))
            self.assertIsNone(gap())
        (self.home / 'auth.json').unlink()
        (self.home / 'config.toml').write_text('cli_auth_credentials_store = "keyring"')
        self.assertIsNone(gap())

    def test_mistral(self):
        for key, data, want in ((None, None, 'login'), ('made-up', None, None), ('made-up', {'signed_out': True}, 'login'),
                                ('made-up', {}, None)):
            with patch.object(collectors, '_mistral_key', return_value=key):
                self.assertEqual(collectors.login_gap('mistral', data), want)

    def test_antigravity_asks_agy(self):
        for binary, code, data, want in ((None, 0, None, 'program'), ('agy.exe', 1, None, 'login'), ('agy.exe', 0, None, None),
                                         ('agy.exe', 2, None, None), ('agy.exe', 1, {'h5': {'pct': 3}}, None)):
            with patch.object(collectors, '_agy_binary', return_value=binary), \
                    patch.object(collectors, '_run', return_value=(b'', code)):
                self.assertEqual(collectors.login_gap('antigravity', data), want)
        with patch.object(collectors, '_agy_binary', return_value='agy.exe'), \
                patch.object(collectors, '_run', side_effect=OSError), patch.object(collectors, '_dbg'):
            self.assertIsNone(collectors.login_gap('antigravity', None))

    def test_copilot(self):
        for binary, data, want in (('copilot', {'signed_out': True}, 'login'), (None, None, 'program'), ('copilot', None, None),
                                   ('copilot', {'month': {'pct': 3}}, None)):
            with patch.object(collectors, 'program', return_value=binary):
                self.assertEqual(collectors.login_gap('copilot', data), want)

    def test_copilot_quota(self):
        def answer(**premium):
            return collectors.copilot_answer({'quotaSnapshots': {'premium_interactions': premium}})['month']
        soon, now = '2099-01-01T00:00:00Z', datetime.now(timezone.utc).isoformat()
        self.assertEqual(answer(remainingPercentage=75, entitlementRequests=200, resetDate=soon), {'pct': 25, 'reset': soon})
        self.assertEqual(answer(remainingPercentage=100, resetDate=now), {'pct': 0})      # this very moment is no reset
        self.assertEqual(answer(remainingPercentage=-20), {'pct': 100})
        self.assertEqual(answer(entitlementRequests=-1)['note'], 'unlimited')
        self.assertEqual(answer()['note'], 'not reported')
        self.assertEqual(answer(remainingPercentage=75, entitlementRequests=200, usedRequests=50), {'pct': 25, 'count': (50, 200)})
        self.assertEqual(answer(remainingPercentage=75, entitlementRequests=200, usedRequests=0), {'pct': 25})      # they disagree
        self.assertIsNone(collectors.copilot_answer(None))

    def test_the_scan_carries_it_to_the_card(self):
        with patch.object(collectors, 'claude_remote_usage', return_value=None):
            raw = collectors.collect_all({k: k == 'claude' for k in widget.SERVICES})
        self.assertEqual(raw['logins'], {'claude': 'login'})
        rows, meta = widget._remote_windows('claude', raw)
        self.assertEqual({r['note'] for r in rows.values()}, {widget.SIGN_IN})
        self.assertEqual(meta, {'sign_in': 'login'})


class Folder(unittest.TestCase):
    def test_everything_follows_the_chosen_folder(self):
        import os
        import token_usage
        folder = Path(tempfile.mkdtemp(dir=widget.HERE))
        (folder / '.credentials.json').write_text(json.dumps({'claudeAiOauth': {'accessToken': 'made-up'}}))
        (folder / '.claude.json').write_text(json.dumps({'oauthAccount': {'organizationRateLimitTier': 'x_max_5x'}}))
        self.addCleanup(collectors.use_folder, 'claude', '')
        with patch.object(collectors, 'HOME', folder / 'nobody'):
            self.assertEqual(collectors.login_gap('claude', None) is None, False)
            self.assertTrue(collectors.use_folder('claude', str(folder)))
            self.assertFalse(collectors.use_folder('claude', str(folder)))
            self.assertIsNone(collectors.login_gap('claude', None))
            self.assertTrue(collectors.login_state()['claude'])
            self.assertEqual(collectors.claude_plan_info(), 'Max 5x')
            self.assertEqual(token_usage._bases()['claude'], folder / 'projects')
        collectors.use_folder('claude', '')
        self.assertNotIn('CLAUDE_CONFIG_DIR', os.environ)

    def test_a_variable_the_user_had_comes_back(self):
        import os
        with patch.dict('os.environ', {'CODEX_HOME': 'theirs'}):
            collectors.use_folder('codex', 'a')
            collectors.use_folder('codex', 'b')
            self.assertEqual((os.environ['CODEX_HOME'], collectors.own_environment()['CODEX_HOME']), ('b', 'theirs'))
            collectors.use_folder('codex', '')
            self.assertEqual(os.environ['CODEX_HOME'], 'theirs')

    def test_another_account_takes_the_old_numbers_with_it(self):
        kept = dict(collectors._remote_cache)
        self.addCleanup(collectors._remote_cache.update, kept)
        file = collectors._snapshot_path()
        file.write_text('{}')
        collectors._remote_cache['data'] = {'h5': {'pct': 1}}
        collectors.forget_account('claude')
        self.assertIsNone(collectors._remote_cache['data'])
        self.assertFalse(file.exists())


class Accounts(unittest.TestCase):
    """Two accounts of one service side by side."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(dir=widget.HERE))
        (self.folder / '.credentials.json').write_text(json.dumps({'claudeAiOauth': {'accessToken': 'second'}}))
        (self.folder / '.claude.json').write_text(json.dumps({'oauthAccount': {'organizationRateLimitTier': 'x_max_20x'}}))
        for cache in (collectors._remote_cache, collectors._codex_cache, collectors._mistral_cache):
            self.addCleanup(cache.update, dict(cache))
        self.addCleanup(self.tidy)
        collectors.use_folder('claude-2', str(self.folder))

    def tidy(self):
        for key in list(collectors.ACCOUNTS):
            collectors.drop_account(key)
            widget.SERVICES.pop(key, None)
        (widget.HERE / 'settings.json').unlink(missing_ok=True)

    def ask(self, key, pct):
        seen = []

        def response(req, timeout):
            seen.append(req.get_header('Authorization'))
            return io.BytesIO(json.dumps({'five_hour': {'utilization': pct, 'resets_at': None}, 'seven_day': None, 'limits': []}).encode())
        with patch.object(collectors, '_response', response):
            return seen, collectors.claude_remote_usage(max_age=0, key=key)

    def test_each_has_its_own_sign_in_numbers_and_file(self):
        collectors._remote_cache.update(at=0.0, data=None, retry=0.0, loaded=True)
        home = self.folder / 'first'
        (home / '.claude').mkdir(parents=True)
        (home / '.claude' / '.credentials.json').write_text(json.dumps({'claudeAiOauth': {'accessToken': 'first'}}))
        with patch.object(collectors, 'HOME', home):
            for key, token, pct in (('claude', 'first', 10), ('claude-2', 'second', 70)):
                seen, got = self.ask(key, pct)
                self.assertEqual((seen, got['h5']['pct']), (['Bearer ' + token], pct))
        self.assertEqual(collectors._remote_cache['data']['h5']['pct'], 10)
        files = [collectors._snapshot_path(k) for k in ('claude', 'claude-2')]
        self.assertEqual([json.loads(f.read_text())['data']['h5']['pct'] for f in files], [10, 70])
        collectors.drop_account('claude-2')
        self.assertEqual([f.exists() for f in files], [True, False])
        self.assertTrue((self.folder / '.credentials.json').exists())        # the sign-in itself stays
        files[0].unlink()

    def test_the_scan_keeps_them_apart(self):
        read = lambda max_age=120, key='claude': {'h5': {'pct': 70 if key == 'claude-2' else 10, 'reset': None}}
        with patch.object(collectors, 'claude_remote_usage', read), patch.object(collectors, 'login_gap', return_value=None):
            raw = collectors.collect_all({**{k: k == 'claude' for k in widget.SERVICES}, 'claude-2': True})
        self.assertEqual(raw['claude-2_remote']['plan'], 'Max 20x')
        self.assertNotIn('plan', raw['claude_remote'])
        self.assertEqual([widget._remote_windows(k, raw)[0]['h5']['pct'] for k in ('claude', 'claude-2')], [10, 70])
        self.assertTrue(collectors.answered('claude-2', raw))
        self.assertFalse(collectors.answered('codex-2', raw))
        self.assertEqual(collectors.live_key('codex-2'), 'codex-2_rl')

    def test_a_program_gets_the_folder_of_its_account(self):
        self.assertIsNone(collectors.account_environment('claude'))
        self.assertEqual(collectors.account_environment('claude-2')['CLAUDE_CONFIG_DIR'], str(self.folder))
        self.assertNotIn('CLAUDE_CONFIG_DIR', os.environ)
        new, calls = self.folder / 'new', []
        collectors.use_folder('codex-2', str(new))
        with patch.object(collectors, 'program', return_value='codex.exe'), patch.object(
                cli_login.subprocess, 'Popen', side_effect=lambda command, **k: calls.append((command, k['env']['CODEX_HOME'])) or
                type('P', (), {'wait': lambda self: 0})()):
            done = threading.Event()
            cli_login.start('codex-2', done.set)
            self.assertTrue(done.wait(20))
        self.assertEqual(calls, [(['codex.exe', 'login'], str(new))])
        self.assertTrue(new.is_dir())

    def test_another_copilot_never_borrows_a_sign_in(self):
        home = self.folder / 'copilot'
        home.mkdir()
        collectors.use_folder('copilot-2', str(home))
        with patch.dict(os.environ, {'GH_TOKEN': 'x', 'GITHUB_TOKEN': 'x', 'COPILOT_GITHUB_TOKEN': 'x'}):
            env = collectors.account_environment('copilot-2')
        self.assertEqual((env['COPILOT_HOME'], [k for k in env if k in ('GH_TOKEN', 'GITHUB_TOKEN', 'COPILOT_GITHUB_TOKEN')]), (str(home), []))
        (home / 'config.json').write_text('// written at every start\n{}')
        import sandbox
        with patch.object(collectors, 'program', return_value='copilot.exe'), patch('subprocess.Popen') as run:
            self.assertEqual(sandbox.copilot_live('copilot-2'), {'signed_out': True})
            run.assert_not_called()
            self.assertEqual(collectors.login_gap('copilot-2', {'signed_out': True}), 'login')
        self.assertIsNone(collectors.login_state()['copilot-2'])
        (home / 'config.json').write_text('{"lastLoggedInUser": {"host": "https://github.com", "login": "made-up"}}')
        self.assertTrue(collectors.has_login('copilot-2', str(home)))
        self.assertIsNotNone(collectors.login_state()['copilot-2'])

        def answers(kind):
            said = b''.join(b'Content-Length: %d\r\n\r\n' % len(b) + b for b in (json.dumps(x).encode() for x in (
                {'id': 1, 'result': {'isAuthenticated': True, 'authType': kind}},
                {'id': 2, 'result': {'quotaSnapshots': {'premium_interactions': {'remainingPercentage': 75}}}})))
            proc = MagicMock(stdout=io.BytesIO(said))
            proc.poll.return_value = 0
            with patch.object(collectors, 'program', return_value='copilot.exe'), patch('subprocess.Popen', return_value=proc) as run:
                return sandbox.copilot_live('copilot-2'), run.call_args.kwargs['env']['COPILOT_HOME']
        self.assertEqual(answers('gh-cli'), ({'signed_out': True}, str(home)))
        self.assertEqual(answers('user')[0]['month']['pct'], 25)

    def test_another_mistral_uses_its_own_key(self):
        import api_usage
        kept, seen = {}, []
        ring = type('R', (), {'get_password': lambda s, n, u: kept.get(n), 'set_password': lambda s, n, u, v: kept.update({n: v}),
                              'delete_password': lambda s, n, u: kept.pop(n)})()
        collectors.use_folder('mistral-2', '')

        def response(req, timeout):
            seen.append(req.get_header('Authorization'))
            r = io.BytesIO(json.dumps({'vibe_budget': {'initial_budget': 10, 'usage_percentage': 40}}).encode())
            r.headers = {}
            return r
        with patch.object(api_usage, '_ring', lambda: ring), patch.object(collectors, '_response', response):
            self.assertIsNone(collectors.mistral_usage(key='mistral-2'))
            self.assertEqual(collectors.login_gap('mistral-2', None), 'login')
            api_usage.keep_account_key('mistral-2', 'made-up-mistral-key')
            self.assertNotIn('made-up', str(kept))
            self.assertEqual(collectors.mistral_usage(key='mistral-2')['month']['pct'], 40)
            api_usage.keep_account_key('mistral-2', None)
        self.assertEqual((set(seen), kept), ({'Bearer made-up-mistral-key'}, {}))
        self.assertNotEqual((collectors._mistral_cache['data'] or {}).get('month', {}).get('pct'), 40)
        import token_usage
        self.assertEqual(len([1 for name, _ in token_usage._folders() if name == 'mistral']), 1)

    def test_no_folder_is_read_twice(self):
        self.assertTrue(collectors.folder_taken('claude-3', str(self.folder)))
        self.assertTrue(collectors.folder_taken('claude', str(self.folder)))
        self.assertFalse(collectors.folder_taken('claude-2', str(self.folder)))      # its own
        self.assertFalse(collectors.folder_taken('codex-2', str(self.folder)))       # another service
        self.assertTrue(collectors.folder_taken('claude-3', str(collectors.HOME / '.claude')))

    def test_tokens_are_counted_in_every_folder_once(self):
        import token_usage
        want = ('claude', self.folder / 'projects')
        self.assertEqual(token_usage._folders().count(want), 1)
        env = token_usage.share_accounts()
        with patch.dict(os.environ, env), patch.dict(collectors.ACCOUNTS, clear=True):         # in the counting process
            self.assertEqual(token_usage._folders().count(want), 1)
        with patch.dict(collectors.ACCOUNTS, {'claude-3': str(self.folder)}):
            self.assertEqual(token_usage._folders().count(want), 1)

    def test_settings_bring_the_accounts_back(self):
        def load(**changed):
            data = {'schema': widget.SCHEMA, 'computer': widget.this_computer(), 'icon': 'claude-2', 'services': {
                'claude-2': {'name': 'Work', 'folder': str(self.folder), 'enabled': True},
                'claude-3': {'name': 'No folder'}, 'copilot-2': {'name': 'No folder'}, 'cursor-2': {'name': 'Cursor B'},
                'mistral-2': {'name': 'Mistral B'}, 'antigravity-2': {'name': 'Cannot be'}}, **changed}
            (widget.HERE / 'settings.json').write_text(json.dumps(data))
            return widget.load_cfg()
        s = load()
        self.assertEqual(list(widget.SERVICES)[:3], ['claude', 'claude-2', 'codex'])
        self.assertEqual((widget.SERVICES['claude-2']['name'], s['icon'], s['services']['claude-2']['plan']), ('Work', 'claude-2', 'Max 20x'))
        for key in ('claude-3', 'copilot-2', 'antigravity-2'):
            self.assertNotIn(key, s['services'])
        self.assertEqual(collectors.ACCOUNTS, {'claude-2': str(self.folder), 'cursor-2': '', 'mistral-2': ''})
        s = load(computer='another')
        self.assertNotIn('claude-2', s['services'])
        self.assertEqual((collectors.ACCOUNTS, s['icon']), ({}, 'all'))


class SignIn(unittest.TestCase):
    def run_program(self, code):
        """start() with a real, harmless process in the place of the service's program."""
        done, real = threading.Event(), cli_login.subprocess.Popen
        with patch.object(collectors, 'program', return_value='codex.exe'), \
                patch.object(cli_login.subprocess, 'Popen', side_effect=lambda command, **k: (
                    self.assertEqual(command, ['codex.exe', 'login']), real([sys.executable, '-c', code], creationflags=getattr(
                        cli_login.subprocess, 'CREATE_NO_WINDOW', 0)))[1]):
            cli_login.start('codex', done.set)
        return done

    def test_success_failure_and_cancel(self):
        self.addCleanup(cli_login._failed.clear)
        self.assertTrue(self.run_program('pass').wait(20))
        self.assertEqual(cli_login.state('codex'), '')
        self.assertTrue(self.run_program('raise SystemExit(1)').wait(20))
        self.assertEqual(cli_login.state('codex'), 'failed')
        done = self.run_program('import time; time.sleep(60)')
        proc = cli_login._running['codex']
        self.assertEqual(cli_login.state('codex'), 'waiting')
        cli_login.cancel('codex')
        self.assertEqual(cli_login.state('codex'), '')
        proc.wait(20)
        self.assertFalse(done.wait(.3))

    def test_a_program_that_is_gone(self):
        self.addCleanup(cli_login._failed.clear)
        with patch.object(collectors, 'program', return_value=None), patch.object(collectors, '_dbg'):
            cli_login.start('claude')
        self.assertEqual(cli_login.state('claude'), 'failed')


if __name__ == '__main__':
    unittest.main()
