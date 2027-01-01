"""ClaWus's own sign-in to Cursor: only a confirmed one is kept, encrypted, and never written anywhere else."""
import base64
import hashlib
import io
import json
import os
import unittest
import urllib.error
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import collectors
import cursor_login
import widget
import sandbox  # noqa: F401
from test_api import Ring

TOKEN = 'eyJ' + 'made-up-token.' * 60


@unittest.skipUnless(os.name == 'nt', 'Windows encryption')
class SignIn(unittest.TestCase):
    def setUp(self):
        import api_usage
        self.ring, self.opened, self.asked, self.log = Ring(), [], [], []
        for p in (mock.patch.object(api_usage, '_ring', lambda: self.ring), mock.patch.object(cursor_login, 'PAUSE', 0),
                  mock.patch.object(cursor_login, '_states', {}), mock.patch.object(cursor_login, '_runs', {}),
                  mock.patch.object(cursor_login, '_kept', {}),
                  mock.patch.object(cursor_login.webbrowser, 'open', self.opened.append),
                  mock.patch.object(collectors, '_dbg', self.log.append)):
            p.start()
            self.addCleanup(p.stop)

    def test_the_card_knows_whether_a_sign_in_is_kept(self):
        self.assertFalse(sandbox.signed())
        cursor_login._keep('cursor', TOKEN)
        self.assertTrue(sandbox.signed())
        with mock.patch.object(cursor_login, 'token') as look:               # remembered, not read again
            self.assertTrue(sandbox.signed())
        look.assert_not_called()
        self.assertTrue(cursor_login.sign_out())
        self.assertFalse(sandbox.signed())

    def go(self, *answers, before=lambda: None):
        """One sign-in, with what Cursor answers to each question. The thread runs here, at once."""
        left = list(answers)

        def answer(req, timeout):
            self.asked.append(req)
            before()
            found = left.pop(0)
            if isinstance(found, int):
                raise urllib.error.HTTPError(req.full_url, found, '', {}, None)
            return io.BytesIO(json.dumps(found).encode())
        done = mock.Mock()
        with mock.patch.object(collectors, '_response', answer), mock.patch.object(cursor_login.threading, 'Thread') as thread:
            cursor_login.start(done)
            self.assertEqual(cursor_login.state(), 'waiting')
            call = thread.call_args.kwargs
            call['target'](*call['args'])
        return done

    def test_a_confirmed_sign_in_is_kept_encrypted_and_read_back(self):
        self.go(404, 404, {'accessToken': TOKEN, 'refreshToken': 'the-long-one', 'authId': 'x'}).assert_called_once_with()
        self.assertEqual((cursor_login.state(), cursor_login.token(), len(self.asked)), ('', TOKEN, 3))
        kept = str(self.ring)
        self.assertNotIn('made-up', kept)
        self.assertNotIn('the-long-one', kept)
        self.assertGreater(kept.count(cursor_login.NAME), 1)             # longer than one entry holds
        self.assertTrue(cursor_login.sign_out())
        self.assertIsNone(cursor_login.token())
        self.assertFalse(self.ring)

    def test_the_page_gets_only_the_hash_and_the_secret_goes_to_cursor_alone(self):
        self.go({'accessToken': TOKEN})
        page, asked = urlsplit(self.opened[0]), urlsplit(self.asked[0].full_url)
        self.assertEqual((page.scheme, page.netloc, asked.scheme, asked.netloc), ('https', 'cursor.com', 'https', 'api2.cursor.sh'))
        shown, sent = parse_qs(page.query), parse_qs(asked.query)
        self.assertEqual(shown['uuid'], sent['uuid'])
        self.assertNotIn(sent['verifier'][0], self.opened[0])
        digest = base64.urlsafe_b64encode(hashlib.sha256(sent['verifier'][0].encode()).digest()).rstrip(b'=').decode()
        self.assertEqual(shown['challenge'], [digest])

    def test_a_refusal_or_another_answer_keeps_nothing(self):
        for answer in (403, {}, {'accessToken': 'line\nbreak-not-a-token'}, []):
            self.go(answer).assert_called_once_with()
            self.assertEqual((cursor_login.state(), cursor_login.token()), ('failed', None))
        self.assertFalse([x for x in self.log if 'verifier' in x or 'break' in x])

    def test_the_wait_ends(self):
        with mock.patch.object(cursor_login, 'WAIT', 0):
            self.go()
        self.assertEqual(cursor_login.state(), 'failed')

    def test_a_cancelled_sign_in_is_not_kept(self):
        self.go({'accessToken': TOKEN}, before=cursor_login.cancel).assert_not_called()
        self.assertEqual((cursor_login.state(), cursor_login.token()), ('', None))

    def test_two_accounts_keep_their_sign_ins_apart(self):
        cursor_login._keep('cursor', TOKEN)
        first = dict(self.ring)
        cursor_login._keep('cursor-2', 'second-' + TOKEN)
        self.assertEqual({k: v for k, v in self.ring.items() if k in first}, first)
        self.assertEqual((cursor_login.token(), cursor_login.token('cursor-2')), (TOKEN, 'second-' + TOKEN))
        with mock.patch.dict(collectors.ACCOUNTS, {'cursor-2': ''}), mock.patch.object(collectors, '_cursor_own', cursor_login.token), \
                mock.patch.object(collectors, '_cursor_editor_token') as editor:
            self.assertEqual(collectors._cursor_token('cursor-2'), ('second-' + TOKEN, None))
            self.assertTrue(cursor_login.sign_out('cursor-2'))
            self.assertEqual(collectors.cursor_usage(key='cursor-2'), {'signed_out': True})     # never the editor's
            editor.assert_not_called()
        self.assertEqual(dict(self.ring), first)

    def test_windows_refusing_leaves_no_part(self):
        put, n = self.ring.set_password, []

        def full(*a):
            n.append(1)
            if len(n) > 1:
                raise OSError
            put(*a)
        with mock.patch.object(self.ring, 'set_password', full):
            self.go({'accessToken': TOKEN})
        self.assertEqual((cursor_login.state(), cursor_login.token()), ('store', None))

    def test_the_own_sign_in_comes_first(self):
        with mock.patch.object(collectors, '_cursor_own', return_value='own-token-not-real'), \
                mock.patch.object(collectors, '_cursor_editor_token') as editor:
            self.assertEqual(collectors._cursor_token(), ('own-token-not-real', None))
            self.assertIsNotNone(collectors.login_state().get('cursor'))
            editor.assert_not_called()

    def test_locked_and_signed_out_both_ask_for_a_sign_in(self):
        for raw in ({'managed_login': True}, {'signed_out': True}):
            rows, _ = widget._remote_windows('cursor', {'cursor_remote': raw})
            self.assertEqual({r['note'] for r in rows.values()}, {widget.SIGN_IN})


if __name__ == '__main__':
    unittest.main()
