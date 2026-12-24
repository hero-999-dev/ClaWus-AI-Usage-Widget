import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock
import collectors
import office_bridge
import widget
import sandbox  # noqa: F401
from cursor_plan import parse_cursor_plan


def plan():
    return {'enabled': True, 'billingCycleEnd': '1799095784000',
            'planUsage': {'remaining': 2000, 'limit': 2000, 'totalPercentUsed': 0,
                          'autoPercentUsed': 0, 'apiPercentUsed': 0}}


class CursorLogin(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        patch = mock.patch.dict(os.environ, APPDATA=temp.name)
        patch.start()
        self.addCleanup(patch.stop)
        self.login = Path(temp.name) / 'Cursor' / 'auth.json'
        self.login.parent.mkdir()
        self.token = 'test-session-not-real'
        self.login.write_text(json.dumps({'accessToken': self.token}), encoding='utf-8-sig')
        cache = mock.patch.object(collectors, '_cursor_cache', {'data': None, 'at': 0})
        cache.start()
        self.addCleanup(cache.stop)

    def test_explicit_cli_login_wins_and_never_appears_in_export(self):
        def fake(req, timeout):
            self.assertEqual(req.full_url,'https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage')
            self.assertEqual(req.get_method(), 'POST')
            self.assertEqual(req.data,b'{}')
            self.assertEqual(req.headers['Authorization'],'Bearer ' + self.token)
            return io.BytesIO(json.dumps(plan()).encode())
        with mock.patch.object(collectors, '_cursor_editor_token') as editor, \
                mock.patch.object(collectors, '_response', side_effect=fake) as read:
            d = collectors.cursor_usage()
            self.assertEqual(collectors.cursor_usage(),d)
            self.assertEqual(read.call_count,1)
            editor.assert_not_called()
        raw = {'cursor_remote':d}
        snap = office_bridge.make_snapshot(raw)
        self.assertNotIn(self.token,json.dumps((raw,snap)))
        r = snap['providers']['cursor']
        self.assertEqual(r['status'],'ok')
        self.assertEqual([(w['scope'],w['period']) for w in r['windows']],
                         [('all','month'),('auto','month'),('api','month')])
        self.assertEqual([w['money'] for w in r['windows'] if 'money' in w],
                         [{'used':0.0,'cap':20.0,'currency':'USD'}])
        slots,_ = widget._remote_windows('cursor',raw)
        self.assertEqual([slots[k]['label'] for k in ('h5','week','month')],['Auto','API','Total'])
        self.assertTrue(all(w['period']=='month' for w in slots.values()))

    def test_managed_login_does_not_mean_signed_out_or_transfer_previous_quota(self):
        with mock.patch.object(collectors,'_response',return_value=io.BytesIO(json.dumps(plan()).encode())):
            first = collectors.cursor_usage()
        old = office_bridge.make_snapshot({'cursor_remote':first})
        self.assertEqual(len(old['providers']['cursor']['windows']),3)
        self.login.write_text(json.dumps({'storedIn':'os-secret-store'}),encoding='utf-8')
        with mock.patch.object(collectors,'_cursor_editor_token') as token, mock.patch.object(collectors,'_response') as read:
            next_reading = collectors.cursor_usage()
            token.assert_not_called()
            read.assert_not_called()
        self.assertEqual(next_reading,{'managed_login':True})
        self.assertIsNone(collectors._cursor_cache['session'])
        raw={'cursor_remote':next_reading}
        out=office_bridge.merge(old,office_bridge.make_snapshot(raw))
        self.assertEqual(out['providers']['cursor'],{'status':'managed_login','windows':[]})
        slots,_ = widget._remote_windows('cursor',raw)
        self.assertEqual(len(slots),3)
        for val in slots.values():
            self.assertTrue(val.get('na'))
            self.assertNotIn('pct',val)
            self.assertNotIn('signed out',val['note'])

    def test_expired_login_does_not_change_account(self):
        error = urllib.error.HTTPError('https://api2.cursor.sh',401,'Expired',{},io.BytesIO(b''))
        with mock.patch.object(collectors, '_cursor_editor_token') as editor, \
                mock.patch.object(collectors, '_urlopen', side_effect=error):
            self.assertTrue(collectors.cursor_usage()['signed_out'])
            editor.assert_not_called()

    def test_invalid_cli_login_and_relative_base_are_not_forwarded(self):
        with mock.patch.object(collectors, '_cursor_editor_token') as editor, \
                mock.patch.object(collectors, '_response') as read:
            for value in ('{}','{','{"accessToken":"cursor-safe-storage:abc"}',
                          json.dumps({'accessToken':'line\nbreak-not-a-token'})):
                self.login.write_text(value,encoding='utf-8')
                self.assertTrue(collectors.cursor_usage()['signed_out'])
            with mock.patch.dict(os.environ, APPDATA='.'):
                self.assertEqual(collectors._cursor_token(),(None,None))
            editor.assert_not_called()
            read.assert_not_called()

    def test_editor_only_when_login_file_absent(self):
        self.login.unlink()
        with mock.patch.object(collectors,'_cursor_editor_token',return_value=('legacy','pro')):
            self.assertEqual(collectors._cursor_token(),('legacy','pro'))

    def test_observation_time_survives_timeout_and_is_isolated_across_logins(self):
        with mock.patch.object(collectors,'_response',return_value=io.BytesIO(json.dumps(plan()).encode())):
            first = collectors.cursor_usage()
        with mock.patch.object(collectors,'_response',side_effect=TimeoutError()):
            with mock.patch('time.time',return_value=first['fetched']+90):
                second = collectors.cursor_usage()
            self.assertTrue(second['stale'])
            self.assertEqual(first['fetched'],second['fetched'])
            self.login.write_text(json.dumps({'accessToken':self.token+'-other'}),encoding='utf-8')
            self.assertIsNone(collectors.cursor_usage())
        self.assertNotIn(self.token,str(collectors._cursor_cache))

    def test_cross_provider_and_cross_period_scope_cannot_add_money(self):
        now = int(time.time()*1000)
        w = dict(scope='api',period='month',used=2,observed=now,source='service',
                 money={'used':1,'cap':20,'currency':'USD'})
        group = {'status':'ok','windows':[w,dict(w, period='week')]}
        cleaned = office_bridge.sanitize({'schema':1,'providers':{'cursor':group,'mistral':group}},now)
        self.assertEqual(cleaned['providers']['mistral']['windows'],[])
        self.assertEqual(len(cleaned['providers']['cursor']['windows']),1)
        self.assertNotIn('money',cleaned['providers']['cursor']['windows'][0])

    def test_disabled_plan_does_not_count_as_fresh_zero(self):
        self.assertIsNone(parse_cursor_plan(dict(plan(),enabled=False)))
        self.assertIsNone(parse_cursor_plan(dict(plan(),enabled='false')))
        self.assertIsNone(parse_cursor_plan(dict(plan(),planUsage={'limit':2000})))

    def test_raw_json_rejects_underflow_before_float_conversion(self):
        with mock.patch.object(collectors,'_response',return_value=io.BytesIO(
                b'{"planUsage":{"totalPercentUsed":-1e-400}}')):
            self.assertIsNone(collectors.cursor_usage())

    def test_raw_json_millisecond_and_percentage_roundtrip(self):
        with mock.patch.object(collectors,'_response',return_value=io.BytesIO(
                b'{"planUsage":{"totalPercentUsed":2.125},"billingCycleEnd":1767225600123}')):
            m = collectors.cursor_usage()['month']
        self.assertEqual(m['pct'],2.125)
        self.assertEqual(office_bridge.stamp(m['reset']),1767225600123)
