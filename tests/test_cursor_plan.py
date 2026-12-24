import unittest

from cursor_plan import parse_cursor_plan

RESET_MS = 1767225600000  # 2026-01-01T00:00:00Z
RESET_ISO = '2026-01-01T00:00:00Z'


def sample(**plan):
    base = {'totalPercentUsed': 42.5, 'autoPercentUsed': 30,
            'apiPercentUsed': 12.5, 'limit': 2000, 'totalSpend': 850}
    base.update(plan)
    return {'planUsage': base, 'billingCycleEnd': RESET_MS}


class ParseCursorPlanTests(unittest.TestCase):
    def test_subnormal_input_is_not_zero_usage(self):
        for value in ('-1e-400', '1e-400', '1e-999999', '1_0', '-0.0', 'NaN', 'Infinity'):
            self.assertIsNone(parse_cursor_plan(sample(totalPercentUsed=value)), value)
        out = parse_cursor_plan(sample(autoPercentUsed='-1e-400', apiPercentUsed='0.00'))
        self.assertEqual([(x['scope'],x['pct']) for x in out['scoped']], [('api',0)])

    def test_millisecond_precision_survives_the_export(self):
        data = sample()
        data['billingCycleEnd'] = RESET_MS + 123
        out = parse_cursor_plan(data)
        self.assertEqual(out['month']['reset'], '2026-01-01T00:00:00.123Z')
        self.assertTrue(all(x['reset'] == out['month']['reset'] for x in out['scoped']))
        data['billingCycleEnd'] = RESET_MS + 0.5
        self.assertIsNone(parse_cursor_plan(data)['month']['reset'])

    def test_subcent_is_not_rounded_to_a_zero_charge(self):
        self.assertEqual(parse_cursor_plan(sample(totalSpend='0.2'))['month']['pool'],(0.002,20))
        self.assertIsNone(parse_cursor_plan(sample(totalSpend='1e-400'))['month']['pool'])

    def test_valid_full(self):
        out = parse_cursor_plan(sample())
        self.assertEqual(out['month'], {'pct': 42.5, 'reset': RESET_ISO,
                                        'pool': (8.5, 20.0)})
        self.assertEqual([s['scope'] for s in out['scoped']], ['auto', 'api'])
        self.assertTrue(all(s['period'] == 'month' and s['reset'] == RESET_ISO
                            for s in out['scoped']))

    def test_zero_percent_is_valid(self):
        out = parse_cursor_plan(sample(totalPercentUsed=0, autoPercentUsed=0))
        self.assertEqual(out['month']['pct'], 0.0)
        self.assertEqual(out['scoped'][0]['pct'], 0.0)

    def test_missing_or_invalid_total_returns_none(self):
        data = sample()
        del data['planUsage']['totalPercentUsed']
        self.assertIsNone(parse_cursor_plan(data))
        for bad in ('NaN', '', True, False, -1, None, 'abc',
                    float('inf'), float('nan'), 10 ** 400):
            self.assertIsNone(parse_cursor_plan(sample(totalPercentUsed=bad)), bad)
        self.assertIsNone(parse_cursor_plan(None))
        self.assertIsNone(parse_cursor_plan({}))

    def test_invalid_scope_is_skipped_not_zeroed(self):
        out = parse_cursor_plan(sample(autoPercentUsed=None, apiPercentUsed='x'))
        self.assertEqual(out['scoped'], [])

    def test_partial_scoped_keeps_valid_item(self):
        out = parse_cursor_plan(sample(apiPercentUsed=False))
        self.assertEqual([s['scope'] for s in out['scoped']], ['auto'])
        self.assertEqual(out['scoped'][0]['pct'], 30.0)

    def test_spend_derived_from_remaining(self):
        data = sample(remaining=500)
        del data['planUsage']['totalSpend']
        self.assertEqual(parse_cursor_plan(data)['month']['pool'], (15.0, 20.0))

    def test_broken_spend_not_overridden_by_remaining(self):
        out = parse_cursor_plan(sample(totalSpend='bozuk', remaining=500))
        self.assertIsNone(out['month']['pool'])
        out = parse_cursor_plan(sample(totalSpend=-5, remaining=500))
        self.assertIsNone(out['month']['pool'])

    def test_zero_spend_is_valid(self):
        out = parse_cursor_plan(sample(totalSpend=0))
        self.assertEqual(out['month']['pool'], (0.0, 20.0))

    def test_zero_limit_gives_no_pool(self):
        out = parse_cursor_plan(sample(limit=0))
        self.assertIsNone(out['month']['pool'])
        self.assertEqual(out['month']['pct'], 42.5)

    def test_pool_none_when_underivable(self):
        data = sample(remaining=5000)
        del data['planUsage']['totalSpend']
        self.assertIsNone(parse_cursor_plan(data)['month']['pool'])
        self.assertIsNone(parse_cursor_plan(sample(limit=None))['month']['pool'])
        self.assertIsNone(parse_cursor_plan(sample(limit=10 ** 400))['month']['pool'])

    def test_string_int64_and_bad_reset(self):
        data = sample(totalPercentUsed='10')
        data['billingCycleEnd'] = str(RESET_MS)
        out = parse_cursor_plan(data)
        self.assertEqual((out['month']['pct'], out['month']['reset']), (10.0, RESET_ISO))
        data['billingCycleEnd'] = 'later'
        self.assertIsNone(parse_cursor_plan(data)['month']['reset'])
        data['billingCycleEnd'] = 10 ** 400
        self.assertIsNone(parse_cursor_plan(data)['month']['reset'])

    def test_reset_falls_back_to_plan_usage(self):
        data = sample(billingCycleEnd=RESET_MS)
        del data['billingCycleEnd']
        out = parse_cursor_plan(data)
        self.assertEqual(out['month']['reset'], RESET_ISO)
        self.assertEqual(out['scoped'][0]['reset'], RESET_ISO)


if __name__ == '__main__':
    unittest.main()
