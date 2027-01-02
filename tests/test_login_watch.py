"""A changed login is noticed without help, and the next scan asks again."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sandbox  # noqa: F401
import collectors


class LoginWatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = self.home / 'Cursor' / 'User' / 'globalStorage' / 'state.vscdb'
        for p in (patch.object(collectors, 'HOME', self.home),
                  patch.dict(os.environ, {'APPDATA': str(self.home)}),
                  patch.object(collectors, '_mistral_key', return_value=None),
                  patch.object(collectors, '_antigravity_credential', return_value=None)):
            p.start()
            self.addCleanup(p.stop)

    def _editor(self, token):
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute('CREATE TABLE IF NOT EXISTS ItemTable (key TEXT PRIMARY KEY, value BLOB)')
            con.execute('DELETE FROM ItemTable')
            if token:
                con.execute("INSERT INTO ItemTable VALUES ('cursorAuth/accessToken', ?)", (token,))

    def test_cursor_sign_out_uninstall_and_new_login_are_each_seen(self):
        self._editor('cursor-safe-storage:one')
        first = collectors.login_state()['cursor']
        self.assertEqual(first, collectors.login_state()['cursor'])
        self._editor(None)
        self.assertIsNone(collectors.login_state()['cursor'])
        self.db.unlink()
        self.assertIsNone(collectors.login_state()['cursor'])
        self._editor('cursor-safe-storage:two')
        again = collectors.login_state()['cursor']
        self.assertIsNotNone(again)
        self.assertNotEqual(first, again)

    def test_installed_tells_a_login_from_a_bare_program(self):
        end = '.exe' if os.name == 'nt' else ''
        bin_ = self.home / 'bin'
        bin_.mkdir()
        with patch.object(collectors, 'program_dirs', return_value=[str(bin_)]), \
                patch.dict(os.environ, {'LOCALAPPDATA': str(self.home / 'local'), 'CODEX_HOME': str(self.home / '.codex')}):
            self.assertEqual(collectors.installed(), {})
            for name in ('claude', 'vibe', 'agy'):
                (bin_ / (name + end)).touch()
            self._editor('cursor-safe-storage:one')
            self.assertEqual(collectors.installed(), {'claude': 'program', 'mistral': 'program',
                                                      'antigravity': 'login', 'cursor': 'login'})

    def test_programs_outside_path_are_found_and_asked(self):
        end = '.exe' if os.name == 'nt' else ''
        agy = self.home / 'local' / 'agy' / 'bin' / ('agy' + end)
        codex = self.home / 'npm' / ('codex' + ('.cmd' if os.name == 'nt' else ''))
        for p in (agy, codex):
            p.parent.mkdir(parents=True)
            p.touch(0o755)
        with patch.object(collectors, 'program_dirs', return_value=[]), \
                patch.dict(os.environ, {'LOCALAPPDATA': str(self.home / 'local'), 'CODEX_HOME': str(self.home / '.codex')}), \
                patch.object(collectors, '_dbg'), patch('subprocess.Popen', side_effect=OSError) as run:
            self.assertEqual(collectors.installed(), {'codex': 'program', 'antigravity': 'login'})
            self.assertIsNone(collectors._agy_cli_usage())
        self.assertEqual(Path(run.call_args.args[0][0]), agy)

    def test_an_antigravity_login_counts_only_with_agy(self):
        app = self.home / 'local' / 'Programs' / 'antigravity' / 'Antigravity.exe'
        agy = self.home / '.local' / 'bin' / ('agy.exe' if os.name == 'nt' else 'agy')
        with patch.object(collectors, 'program_dirs', return_value=[]), \
                patch.dict(os.environ, {'LOCALAPPDATA': str(self.home / 'local'), 'CODEX_HOME': str(self.home / '.codex')}), \
                patch.object(collectors, '_antigravity_credential', return_value={'refresh_token': 'one'}) as login:
            self.assertIsNone(collectors.login_state()['antigravity'])
            self.assertEqual(collectors.installed(), {})
            app.parent.mkdir(parents=True)
            app.touch()
            self.assertEqual(collectors.installed(), {'antigravity': 'program'})
            agy.parent.mkdir(parents=True)
            agy.touch()
            self.assertEqual(collectors.installed(), {'antigravity': 'login'})
            first = collectors.login_state()['antigravity']
            login.return_value = {'refresh_token': 'two'}                   # another account
            self.assertNotIn(collectors.login_state()['antigravity'], (None, first))

    def test_program_dirs_are_absolute(self):
        with patch.object(os, 'get_exec_path', return_value=['', '.', 'tools', str(self.home)]):
            dirs = collectors.program_dirs()
        self.assertEqual(dirs[0], str(self.home))
        self.assertTrue(all(os.path.isabs(d) for d in dirs))

    def test_unreadable_login_is_left_out_not_reported_as_signed_out(self):
        (self.home / '.claude').mkdir()
        (self.home / '.claude' / '.credentials.json').write_text('{"half', encoding='utf-8')
        self.assertNotIn('claude', collectors.login_state())

    def test_state_never_holds_the_token(self):
        (self.home / '.claude').mkdir()
        (self.home / '.claude' / '.credentials.json').write_text(
            json.dumps({'claudeAiOauth': {'accessToken': 'secret-token'}}), encoding='utf-8')
        self.assertNotIn(b'secret', collectors.login_state()['claude'])

    def test_locked_editor_login_is_signed_in_not_signed_out(self):
        self._editor('cursor-safe-storage:one')
        with patch.dict(collectors._cursor_cache, {'at': 0.0, 'data': None}):
            self.assertEqual(collectors.cursor_usage(), {'managed_login': True})

    def test_new_login_ends_the_back_off_but_refresh_does_not(self):
        with patch.dict(collectors._remote_cache, {'at': 5.0, 'data': {'x': 1}, 'retry': 9e12}):
            collectors.forget()
            self.assertEqual((collectors._remote_cache['at'], collectors._remote_cache['retry']), (0.0, 9e12))
            collectors.forget(['claude'])
            self.assertEqual(collectors._remote_cache['retry'], 0.0)


class NoEstimates(unittest.TestCase):
    def test_conversations_stay_closed_without_a_live_reading(self):
        live = ('claude_remote_usage', 'cursor_usage', 'mistral_usage', 'antigravity_usage', 'copilot_usage')
        ps = [patch.object(collectors, k, return_value=None) for k in live]
        files = Mock(return_value=[])
        ps.append(patch.object(collectors, '_recent_jsonl', files))
        ps.append(patch.object(collectors, '_codex_live', return_value=None))
        ps.append(patch.dict(collectors._codex_cache, at=0.0, data=None, retry=0.0))
        for p in ps:
            p.start()
        try:
            res = collectors.collect_all()
        finally:
            for p in ps:
                p.stop()
        # only Codex: its CLI keeps the server's rate limits in its session files
        self.assertLessEqual({c.args[1] for c in files.call_args_list}, {'codex_rl'})
        self.assertIsNone(res['claude_remote'])
        self.assertTrue(collectors.answered('claude', res))
        self.assertFalse(collectors.answered('claude', {}))


class CodexLive(unittest.TestCase):
    ANSWER = {'rateLimits': {'limitId': 'codex', 'planType': 'prolite', 'secondary': None,
                             'primary': {'usedPercent': 95, 'windowDurationMins': 10080, 'resetsAt': 1798321770},
                             'credits': {'hasCredits': False, 'unlimited': False, 'balance': '0'}}}

    def test_answer_has_the_weekly_window_and_the_plan(self):
        r = collectors.codex_answer(self.ANSWER)
        self.assertEqual((r['week']['pct'], r['plan'], r['source']), (95, 'Pro', 'service'))
        self.assertEqual(r['tier'], 'Pro 100')
        self.assertNotIn('h5', r)
        for bad in (None, {}, {'rateLimits': None}, {'rateLimits': {'limitId': 'other'}}):
            self.assertIsNone(collectors.codex_answer(bad))

    def test_live_first_then_the_newest_record_known(self):
        live = collectors.codex_answer(self.ANSWER)
        old = dict(live, fetched=live['fetched'].replace(year=2020), source='snapshot')
        with patch.dict(collectors._codex_cache, at=0.0, data=None, retry=0.0), \
                patch.object(collectors, '_codex_live', return_value=live) as ask, \
                patch.object(collectors, 'codex_rate_limits', return_value=old):
            self.assertIs(collectors.codex_usage(), live)
            self.assertIs(collectors.codex_usage(), live)
            self.assertEqual(ask.call_count, 1)                  # held for five minutes
            ask.return_value = None
            collectors.forget()
            self.assertIs(collectors.codex_usage(), live)        # newer than the session file
            collectors.codex_usage()
            self.assertEqual(ask.call_count, 2)                  # a failure is not repeated at once
            collectors.forget(['codex'])
            self.assertIs(collectors.codex_usage(), old)         # another account: old answer dropped


if __name__ == '__main__':
    unittest.main()
