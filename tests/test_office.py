import json
import tempfile
import time
import unittest
from pathlib import Path
import collectors
import widget
import sandbox  # noqa: F401
import office_bridge as bridge


class OfficeTests(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time()*1000)

    def test_week_only_is_not_five_hour(self):
        r = {'primary': {'window_minutes':10080, 'used_percent':52, 'resets_at':self.now+350000}}
        rows = bridge.codex_windows(r)
        self.assertEqual(list(rows), ['week'])
        status,_ = widget._remote_windows('codex',{'codex_rl':rows})
        self.assertTrue(status['h5']['na'])

    def test_out_of_order_never_erases_newer_data(self):
        s={'ev':[]}
        for ts,pct in [('2026-11-10T12:15:00Z',18),('2026-11-10T12:13:00Z',1)]:
            v = {'primary': {'window_minutes':300, 'used_percent':pct,'resets_at':self.now}}
            collectors._codex_rl_record({'payload':{'rate_limits':v},'timestamp':ts}, s)
        self.assertEqual(s['ev'][0][1]['primary']['used_percent'],18)

    def test_bad_values_do_not_look_full_or_free(self):
        for v in ['NaN', 'Infinity', -1, True, None, '']:
            self.assertIsNone(bridge.row('month','all',v,self.now,self.now,'service'))
        self.assertFalse(bridge.codex_windows({'primary':{'window_minutes':60,'used_percent':1,'resets_at':self.now}}))
        self.assertEqual(bridge.stamp(1800000000),1800000000000)

    def test_file_omits_personal_data(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)/'o.json'
            snap = bridge.make_snapshot({'claude_remote':{'month':{'pct':20,'period':'week','label':'Fable'}, 'credit':'dummy'}})
            snap['providers']['claude']['test']='dummy'
            bridge.publish(snap,p)
            self.assertNotIn('dummy',p.read_text())
            self.assertEqual(json.loads(p.read_text())['providers']['claude']['windows'][0]['scope'],'fable')
            lock = p.with_suffix('.json.lock')
            self.assertEqual(lock.read_bytes(), b'')
            self.assertEqual(set(p.parent.iterdir()), {p, lock})

    def test_refresh_failure_preserves_age(self):
        first = bridge.make_snapshot({'cursor_remote':{'month':{'pct':80}}}, now=self.now-600000)
        second = bridge.make_snapshot({}, now=self.now)
        out = bridge.merge(first,second,self.now)['providers']['cursor']
        self.assertEqual(out['windows'][0]['observed'],self.now-600000)
        self.assertEqual(out['status'],'unavailable')

    def test_disabled_wins_over_cached(self):
        first = bridge.make_snapshot({'cursor_remote':{'month':{'pct':90}}})
        second = bridge.make_snapshot({},enabled={'cursor':False})
        out=bridge.merge(first,second)['providers']['cursor']
        self.assertEqual(out,{'status':'disabled','windows':[]})

    def test_different_pools_and_blocked_mistral(self):
        providers=bridge.make_snapshot({'antigravity_remote':{'week':{'pct':86},'h5':{'pct':15},
             'month':{'pct':20,'period':'week'}}, 'mistral_remote':{'month':{'na':True,'note':'API blocked'}}})['providers']
        self.assertEqual([x['scope'] for x in providers['google']['windows']],['gemini','external','argon'])
        self.assertEqual(providers['mistral']['status'],'blocked')

    def test_complete_token_events_only(self):
        def event(v):
            return json.dumps({'type':'event_msg','timestamp':self.now,'payload':{'type':'token_count',
                'rate_limits':{'secondary':{'used_percent':v,'resets_at':self.now+50000}}}})
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'events.jsonl'
            p.write_text(event(28)+'\n'+event(32).replace('token_count','agent_message')+'\n'+event(75))
            self.assertEqual(bridge.local_codex(p.parent)['week']['pct'],28)


class CurrencyCounterTests(unittest.TestCase):
    def test_scoped_budget_and_currency_survive_publish(self):
        raw = collectors.mistral_budget({'vibe_budget':{'initial_budget':50, 'currency':'EUR',
            'usage_percentage':20, 'windows':[{'amount':50,'used':'10.0','usage_percentage':20,'name':'month'},
                {'amount':15,'used':1.5,'usage_percentage':10,'name':'5h'}]}})
        s = bridge.make_snapshot({'mistral_remote':raw,'cursor_remote':{'month':{'pct':5, 'pool':(1.25,25)}}})
        s = bridge.sanitize(s)
        self.assertEqual(s['providers']['cursor']['windows'][0]['money'], {'used':1.25,'cap':25,'currency':'USD'})
        b = {it['period']:it['money'] for it in s['providers']['mistral']['windows']}
        self.assertEqual(b['month'],{'used':10,'cap':50,'currency':'EUR'})
        self.assertEqual(b['h5']['used'],1.5)

    def test_unknown_currency_or_cost_absent(self):
        for v in [None,True,-1,'nan','inf']:
            self.assertIsNone(bridge.budget({'currency':'EUR','used':v,'cap':3}))
        self.assertIsNone(bridge.budget({'currency':'???','used':1,'cap':3}))
        self.assertIsNone(bridge.budget({'currency':'USD','used':1,'cap':0}))
        self.assertIsNone(bridge.budget({'used':1,'cap':3}))
        self.assertNotIn('private', bridge.budget({'currency':'USD','used':1,'cap':3,'private':'forgotten'}))

    def test_header_not_treated_as_cash(self):
        s = bridge.make_snapshot({'mistral_remote':{'source':'header','month':{'pct':12,
              'money':{'used':1,'cap':10,'currency':'USD'}}}})
        self.assertNotIn('money',s['providers']['mistral']['windows'][0])

    def test_no_billing_data_from_other_sources(self):
        s=bridge.make_snapshot({'claude_remote':{'h5':{'pct':50,
              'money':{'used':1,'cap':2,'currency':'EUR'}}}})
        self.assertNotIn('money',s['providers']['claude']['windows'][0])

