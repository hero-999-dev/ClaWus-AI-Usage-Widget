"""Sign-in through a service's own program: when a card asks for it, and what the button starts."""
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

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
