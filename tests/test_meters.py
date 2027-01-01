"""Quota adapter and non-generation regression checks. All transports are fakes."""
from __future__ import annotations

import json
import time
import unittest
from unittest.mock import patch, MagicMock

import collectors as c
import office_bridge as b


class Quotas(unittest.TestCase):
    def setUp(self):
        c._mistral_cache.update(at=0, data=None)
        c._antigravity_cache.update(at=0,data=None)

    def tearDown(self):
        self.setUp()

    @staticmethod
    def agy():
        return dict(command={'data':{'groups':[
            {'buckets':[{'id':'gemini-5h','window':'5h','remaining_fraction':.16,'reset_time':'2027-01-02T09:00:00Z'},
                        {'id':'gemini-weekly','window':'weekly','remaining_fraction':1}]},
            {'buckets':[{'id':'3p-5h','window':'5h','remaining_fraction':0},
                        {'id':'3p-weekly','window':'weekly','remaining_fraction':.82}]}
        ]}})

    def test_scoped_windows_and_no_synthetic_argon(self):
        data=c.agy_buckets(self.agy())
        snap=b.make_snapshot({'antigravity_remote':data})['providers']['google']
        self.assertEqual(len(snap['windows']),4)
        actual={(r['scope'],r['period']):r['used'] for r in snap['windows']}
        self.assertEqual(actual,{('gemini','h5'):84,('gemini','week'):0,('external','h5'):100,('external','week'):18})

    def test_incomplete_windows_do_not_become_unused(self):
        payload=self.agy()
        for g in payload['command']['data']['groups']:
            g['buckets'][0]['remaining_fraction']=None
            g['buckets'][1]['remaining_fraction']=float('nan')
        self.assertIsNone(c.agy_buckets(payload))

    def test_unknown_buckets_ignored(self):
        payload=self.agy()
        payload['command']['data']['groups'].append(dict(buckets=[
          dict(id='mystery',window='5h',remaining_fraction=0),dict(id='gemini-year',window='yearly',remaining_fraction=.3)]))
        self.assertEqual(len(c.agy_buckets(payload)['scoped']),4)

    def test_cli_wins_and_caches(self):
        with patch.object(c,'_agy_cli_usage',return_value=c.agy_buckets(self.agy())) as usage,\
             patch.object(c,'_agy_binary',return_value='agy'):
            self.assertEqual(c.antigravity_usage()['h5']['pct'],84)
            self.assertEqual(c.antigravity_usage()['h5']['pct'],84)
            self.assertEqual(usage.call_count,1)

    def test_a_failed_mistral_keeps_the_last_reading(self):
        good={'month':dict(pct=40.0,reset=None,pool=None),'na':['h5','week']}
        now=time.time()
        with patch.object(c,'_mistral_key',return_value='k'),patch.object(c,'_response',side_effect=OSError('down')),\
             patch.object(c,'_dbg') as log:
            c._mistral_cache.update(at=now-900,ok=now-60,data=good)
            c.forget()                                        # the Refresh button
            self.assertEqual(c.mistral_usage()['month']['pct'],40)
            self.assertEqual(c.measured_at()['mistral'],now-60)
            self.assertNotIn('down',str(log.call_args))
            c._mistral_cache.update(ok=now-1200)
            self.assertEqual(c.mistral_usage()['month']['note'],'read 20m ago')
            c._mistral_cache.update(ok=now-4000)
            self.assertIsNone(c.mistral_usage())
        c._mistral_cache.update(at=0.0,ok=0.0,data=None)

    def test_a_failed_agy_keeps_the_last_reading(self):
        import time
        good=c.agy_buckets(self.agy())
        with patch.object(c,'_agy_cli_usage',side_effect=[good,None,None,None]),\
             patch.object(c,'_agy_binary',return_value='agy'):
            c.antigravity_usage()
            read=c.measured_at()['google']
            c.forget()
            self.assertEqual(c.antigravity_usage()['h5']['pct'],84)
            self.assertEqual(c.measured_at()['google'],read)
            c._antigravity_cache.update(at=0.0,ok=time.time()-1200)
            self.assertEqual(c.antigravity_usage()['h5']['note'],'read 20m ago')
            c._antigravity_cache.update(at=0.0,ok=time.time()-4000)
            self.assertIsNone(c.antigravity_usage())
        c._antigravity_cache.update(at=0.0,ok=0.0,data=None)

    def test_without_agy_the_card_says_so_and_nothing_is_asked(self):
        old=b.make_snapshot({'antigravity_remote':c.agy_buckets(self.agy())})
        with patch.object(c,'_agy_binary',return_value=None),patch.object(c,'_urlopen') as http,\
             patch.object(c,'_run') as run,patch.object(c,'_antigravity_credential',return_value={'refresh_token':'r'}):
            data=c.antigravity_usage()
        http.assert_not_called()
        run.assert_not_called()
        self.assertEqual([(data[w]['na'],data[w]['note']) for w in b.PERIODS],[(True,'needs agy')]*3)
        new=b.make_snapshot({'antigravity_remote':data})
        self.assertEqual(new['providers']['google'],{'status':'missing','windows':[]})
        self.assertEqual(len(b.merge(old,new)['providers']['google']['windows']),4)     # the last reading stays in the feed

    def test_vibe_all_three_periods(self):
        d={'vibe_budget':{'initial_budget':125,'usage_percentage':'13.5','reset_at':'2027-01-01T04:00:00Z',
            'windows':[{'name':'week','usage_percentage':34,'resets_at':None},
                       {'name':'5h','usage_percentage':2.8,'resets_at':None},
                       {'name':'seat_month','usage_percentage':97},
                       {'name':'year','usage_percentage':98}]}}
        a=c.mistral_budget(d)
        self.assertEqual(a['month']['pct'],13.5)
        self.assertEqual(a['week']['pct'],34)
        self.assertEqual(a['h5']['pct'],2.8)
        out=b.make_snapshot({'mistral_remote':a})['providers']['mistral']
        self.assertEqual(len(out['windows']),3)
        self.assertTrue(all(w['source']=='service' for w in out['windows']))

    def test_vibe_headers_missing_and_invalid(self):
        self.assertIsNone(c.mistral_budget({}, {'x-ratelimit-limit-tokens-month':'20'}))
        self.assertIsNone(c.mistral_budget({'vibe_budget':{'initial_budget':0,'usage_percentage':0}}))
        self.assertIsNone(c.mistral_budget({'vibe_budget':{'windows':[{'name':'5h','amount':0,'usage_percentage':0}]}}))

    def test_only_readonly_billing_requests(self):
        resp=MagicMock()
        resp.__enter__.return_value.read.return_value=json.dumps({'vibe_budget':{'initial_budget':1,'usage_percentage':2}}).encode()
        with patch.object(c,'_mistral_key',return_value='not-a-real-key'),patch.object(c,'_urlopen',return_value=resp) as http:
            self.assertEqual(c.mistral_usage()['month']['pct'],2)
            self.assertEqual(c.mistral_usage()['month']['pct'],2)
            self.assertEqual(http.call_count,2)
            for args in http.call_args_list:
                req=args.args[0]
                self.assertEqual(req.get_method(),'GET')
                self.assertIn('/billing/',req.full_url)
                self.assertIsNone(req.data)

    def test_services_outside_the_contract_are_not_exported(self):
        self.assertEqual(set(b.SOURCES), {'claude','codex','mistral','google','cursor','copilot'})
        snap = b.make_snapshot({'glm_remote': {'h5': {'pct': 95}},
                                'grok_remote': {'week': {'pct': 88}}})
        self.assertFalse(any(g['windows'] for g in snap['providers'].values()))

    def test_stale_standalone_windows_are_not_republished_or_transferred(self):
        now = int(time.time()*1000)
        old = b.make_snapshot({'mistral_remote': {'month': {'pct': 7}},
                               'cursor_remote': {'month': {'pct': 15}}}, now=now)
        for k in ('grok','glm'):
            old['providers'][k] = {'status': 'ok', 'windows': [dict(
                period='month', scope='all', source='service', observed=now, used=99)]}
        fresh = b.merge(old, {'schema':1, 'providers':{}}, now=now)['providers']
        self.assertEqual(set(fresh), set(b.SOURCES))
        self.assertEqual(fresh['mistral']['windows'][0]['used'], 7)
        self.assertEqual(fresh['cursor']['windows'][0]['used'], 15)

    def test_manual_overrides_automatic_and_stays_timestamped(self):
        old=b.make_snapshot({'codex_rl':{'week':{'pct':12}}})
        settings={'codex':{'mode':'manual','manual':{'week':{'pct':66,'observed':time.time()-840,'reset':'2027-02-01 01:15'}, 'h5':{'pct':0}}}}
        new=b.apply_manual(b.make_snapshot({}),settings,tz=1)
        res=b.merge(old,new)['providers']['codex']
        self.assertTrue(res['manual'])
        self.assertEqual(len(res['windows']),1)
        self.assertEqual(res['windows'][0]['used'],66)
        self.assertEqual(res['windows'][0]['reset'],b.stamp('2027-02-01T00:15:00Z'))
        self.assertLess(res['windows'][0]['observed'],(time.time()-800)*1000)
        self.assertEqual(res['windows'][0]['source'],'manual')
        self.assertFalse(b.merge(new,b.make_snapshot({}))['providers']['codex']['windows'])

    def test_manual_reset_with_unknown_percentage_not_exported(self):
        s={'cursor':{'mode':'manual','manual':{'h5':{'reset':'unknown','observed':time.time()}}}}
        res=b.apply_manual(b.make_snapshot({}),s)
        self.assertEqual(res['providers']['cursor']['windows'],[])

    def test_disabled_services_are_never_polled(self):
        with patch.object(c,'_urlopen',side_effect=AssertionError('unexpected network')) as http,\
             patch.object(c,'_agy_cli_usage') as cli, patch.object(c,'_copilot_live') as cop, patch.object(c,'_grok_live') as grok:
            notices=[]
            data=c.collect_all({k:False for k in ('claude','codex','mistral','cursor','antigravity','copilot','opencode','hermes','grok',*c.KEYED)},notices.append)
            self.assertFalse(data)
            self.assertTrue(notices)
            self.assertEqual(notices[0]['providers']['google']['status'],'disabled')
            http.assert_not_called()
            cli.assert_not_called()
            cop.assert_not_called()
            grok.assert_not_called()


if __name__ == '__main__':
    unittest.main()
