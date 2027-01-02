"""The prices and sums of the subscriptions, with made-up rates."""
import io
import unittest
from datetime import date

import subscriptions as sub
import widget
import sandbox  # noqa: F401

RATES = {'EUR': 1.0, 'USD': 1.25, 'PLN': 5.0, 'GBP': .8, 'TRY': 50.0, 'BRL': 6.0}


class PriceTests(unittest.TestCase):
    def test_every_price_is_of_a_plan_that_has_a_card(self):
        for region, prices in sub.LOCAL.items():
            self.assertIn(region, sub.REGIONS)
            for service, plan in prices:
                if service != 'grok':                 # it says the name of its plan itself
                    self.assertIn('Pro' if plan in ('Pro 100', 'Pro 200') else plan, widget.SERVICES[service]['plans'])
        for _name, unit, _tax in sub.REGIONS.values():
            self.assertIn(unit, sub.CURRENCIES)
        self.assertIn(sub.system_region(), sub.REGIONS)

    def test_a_region_decides_price_currency_and_tax(self):
        self.assertEqual(sub.known('DE', 'claude', 'Pro'), (21.42, 'EUR'))
        self.assertEqual(sub.known('US', 'claude', 'Max 5x'), (100, 'USD'))
        self.assertEqual(sub.known('PL', 'cursor', 'Pro'), (24.6, 'USD'))
        self.assertEqual(sub.known('TR', 'mistral', 'Free'), (0, 'TRY'))
        self.assertEqual(sub.known('PL', 'claude', 'Max 5x'), (449, 'PLN'))
        self.assertEqual(sub.known('PL', 'codex', 'Pro 100'), (439, 'PLN'))
        self.assertEqual(sub.known('PL', 'mistral', 'EDU'), (0, 'PLN'))
        self.assertEqual(sub.known('DE', 'mistral', 'Pro'), (17.84, 'EUR'))
        for unknown in (('TR', 'claude', 'Max 5x'), ('US', 'codex', 'Pro'), ('US', 'copilot', ''), ('XX', 'claude', 'Pro')):
            self.assertIsNone(sub.known(*unknown))

    def test_what_is_typed(self):
        for text, value in (('20', 20), ('12,50', 12.5), ('1.299,99', 1299.99), ('12,999.99', 12999.99), ('0', 0), (' ', None)):
            self.assertEqual(sub.parse_price(text), value, text)
        for text in ('x', '-5', '1,2,3', '5.123'):
            with self.assertRaises(ValueError):
                sub.parse_price(text)
        today = date(2027, 1, 2)
        for text, value in (('03.2026', '2026-03'), ('3/2026', '2026-03'), ('2026-12', '2026-12'), ('', '')):
            self.assertEqual(sub.parse_since(text, today), value, text)
        for text in ('13.2026', '02.2027', '2026', '01.1999', 'x'):
            with self.assertRaises(ValueError):
                sub.parse_since(text, today)
        self.assertEqual([sub.payments(s, today) for s in ('2027-01', '2026-12', '2026-01')], [1, 2, 13])

    def test_student_discounts(self):
        for text, value in (('50', 50), ('12,5', 12.5), ('60.04 %', 60.04), ('100', 100), ('0', None), ('', None)):
            self.assertEqual(sub.parse_discount(text), value, text)
        for text in ('101', '-5', 'x'):
            with self.assertRaises(ValueError):
                sub.parse_discount(text)
        self.assertEqual(sub.less(14.99, sub.student('mistral', 'Pro')), 5.99)
        self.assertEqual(sub.less(None, sub.student('copilot', 'whatever it says')), 0)
        self.assertEqual([sub.less(*x) for x in ((20, None), (None, 50), (20, 50))], [20, None, 10])
        self.assertIsNone(sub.student('claude', 'Pro'))
        self.assertEqual([sub.discount({'student': x}) for x in (50, 0, 101, '50', True, None)], [50, None, None, None, None, None])

    def test_sums(self):
        self.assertEqual(sub.total([(20, 'USD'), (5, 'USD')], 'USD'), [(25, 'USD')])
        self.assertEqual(sub.total([(25, 'USD'), (100, 'PLN')], 'PLN', RATES), [(200, 'PLN')])
        self.assertEqual(sub.total([(25, 'USD'), (100, 'PLN')], 'PLN'), [(25, 'USD'), (100, 'PLN')])
        self.assertEqual(sub.total([(0, 'USD')], 'PLN'), [(0, 'PLN')])
        self.assertEqual(sub.total([], 'PLN'), [])
        answer = b"<Cube currency='USD' rate='1.0585'/><Cube currency='PLN' rate='4.4463'/>"
        self.assertEqual(sub.read_rates(lambda *_a, **_k: io.BytesIO(answer)), {'USD': 1.0585, 'PLN': 4.4463, 'EUR': 1.0})
        with self.assertRaises(ValueError):
            sub.read_rates(lambda *_a, **_k: io.BytesIO(b'<html>'))


if __name__ == '__main__':
    unittest.main()
