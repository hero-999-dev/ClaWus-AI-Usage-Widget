"""What the user's subscriptions cost per month: known prices per region, the user's own, and the sum."""
import re
import sys
import urllib.request
from datetime import date

READ = '2027-01-02'          # when the prices below were looked up

# region: its name, its currency and the sales tax that comes on top of a price in dollars
REGIONS = {
    'BR': ('Brazil', 'BRL', 0), 'FR': ('France', 'EUR', .20), 'DE': ('Germany', 'EUR', .19), 'IT': ('Italy', 'EUR', .22),
    'NL': ('Netherlands', 'EUR', .21), 'PL': ('Poland', 'PLN', .23), 'PT': ('Portugal', 'EUR', .23), 'ES': ('Spain', 'EUR', .21),
    'TR': ('Türkiye', 'TRY', .20), 'GB': ('United Kingdom', 'GBP', .20), 'US': ('United States', 'USD', 0),
    'XX': ('Another country', 'USD', 0)}
CURRENCIES = ('EUR', 'USD', 'GBP', 'PLN', 'TRY', 'BRL')

# Prices for one month as charged there, read on the makers' own pages. Claude outside Poland and the US comes
# from price lists. ChatGPT's are those in OpenAI's App Store entry. What is not certain is missing on purpose.
LOCAL = {
    'US': {('claude', 'Pro'): 20, ('claude', 'Max 5x'): 100, ('claude', 'Max 20x'): 200,
           ('codex', 'Plus'): 20, ('codex', 'Pro 100'): 100, ('codex', 'Pro 200'): 200, ('antigravity', 'Pro'): 19.99},
    'GB': {('claude', 'Pro'): 18, ('claude', 'Max 5x'): 90, ('claude', 'Max 20x'): 180,
           ('codex', 'Plus'): 19.99, ('codex', 'Pro 100'): 88.90, ('codex', 'Pro 200'): 200, ('antigravity', 'Pro'): 18.99},
    'PL': {('claude', 'Pro'): 89, ('claude', 'Max 5x'): 449, ('claude', 'Max 20x'): 899,
           ('codex', 'Plus'): 99.99, ('codex', 'Pro 100'): 439, ('codex', 'Pro 200'): 999.99, ('antigravity', 'Pro'): 97.99},
    'TR': {('claude', 'Pro'): 999.99,
           ('codex', 'Plus'): 999.99, ('codex', 'Pro 100'): 5299.99, ('codex', 'Pro 200'): 9999.99, ('antigravity', 'Pro'): 869.99},
    'BR': {('claude', 'Pro'): 129.90,
           ('codex', 'Plus'): 99.90, ('codex', 'Pro 100'): 524.90, ('codex', 'Pro 200'): 999.90, ('antigravity', 'Pro'): 96.90}}
for _code in ('FR', 'DE', 'IT', 'NL', 'PT', 'ES'):       # Claude: one price before tax in all of them
    _tax = 1 + REGIONS[_code][2]
    LOCAL[_code] = {('claude', plan): round(net * _tax, 2) for plan, net in (('Pro', 18), ('Max 5x', 90), ('Max 20x', 180))}
    LOCAL[_code].update({('codex', 'Plus'): 22.99, ('codex', 'Pro 100'): 102.99, ('codex', 'Pro 200'): 229,
                         ('antigravity', 'Pro'): 21.99})
for _plan, _net in (('Plus', 36.99), ('Premium', 139.99), ('Super', 464.99), ('Ultra', 929.99)):   # said to be before tax
    LOCAL['PL']['grok', _plan] = round(_net * 1.23, 2)
# the same price in dollars everywhere, before tax; Mistral asks the same number in euros
DOLLARS = {('cursor', 'Pro'): 20, ('cursor', 'Ultra'): 200, ('mistral', 'Pro'): 14.99,
           ('grok', 'Plus'): 8, ('grok', 'Premium'): 30, ('grok', 'Super'): 100, ('grok', 'Ultra'): 200}
# Student discounts in percent that the makers offer themselves, read on 2 January 2027: Mistral asks 5.99 instead of
# 14.99 for up to 12 months, GitHub gives Copilot to verified students for nothing. Cursor's and ChatGPT's have ended.
STUDENT = {('mistral', 'Pro'): 60.04, ('copilot', None): 100}
FREE = (('mistral', 'Free'), ('mistral', 'EDU'), ('antigravity', 'Free'), ('grok', 'Free'))

RATES_URL = 'https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml'


def system_region():
    """The country set in Windows, 'XX' when there are no prices for it."""
    if sys.platform != 'win32':
        return 'XX'
    import ctypes
    name = ctypes.create_unicode_buffer(16)
    try:
        ctypes.windll.kernel32.GetUserDefaultGeoName(name, 16)
    except (OSError, AttributeError):
        pass
    return name.value if name.value in REGIONS else 'XX'


def currency(region):
    return REGIONS[region][1]


def known(region, service, plan):
    """(price, currency) per month, or None when it is not known."""
    if (service, plan) in FREE:
        return 0, currency(region)
    if (service, plan) in LOCAL.get(region, {}):
        return LOCAL[region][service, plan], currency(region)
    if (service, plan) in DOLLARS:
        return round(DOLLARS[service, plan] * (1 + REGIONS[region][2]), 2), \
            'EUR' if service == 'mistral' and currency(region) == 'EUR' else 'USD'
    return None


def parse_price(text):
    """"20", "12,50", "1.299,99" or "12,999.99". None for nothing; ValueError for anything else."""
    text = re.sub(r'\s', '', text)
    if not text:
        return None
    if ',' in text and '.' in text:
        text = text.replace(min(',.', key=text.rfind), '')
    if not re.fullmatch(r'\d{1,7}([.,]\d{1,2})?', text):
        raise ValueError
    return float(text.replace(',', '.'))


def parse_discount(text):
    """"50", "12,5" or "50 %" as a number up to 100. None for nothing or 0; ValueError for anything else."""
    off = parse_price(text.replace('%', ''))
    if off and off > 100:
        raise ValueError
    return off or None


def student(service, plan):
    """The maker's own student discount in percent, or None when there is none that is known."""
    return STUDENT.get((service, plan)) or STUDENT.get((service, None))


def discount(cfg):
    """The student discount the user has set for a card, in percent, or None."""
    off = cfg.get('student')
    return off if type(off) in (int, float) and 0 < off <= 100 else None


def less(price, off):
    """A price after the discount. With 100 percent off it is 0, also when the price itself is not known."""
    if off == 100:
        return 0
    return price if price is None or not off else round(price * (100 - off) / 100, 2)


def parse_since(text, today=None):
    """"03.2026", "3/2026" or "2026-03" as "2026-03". '' for nothing; ValueError for anything else or the future."""
    text, today = text.strip(), today or date.today()
    if not text:
        return ''
    found = re.fullmatch(r'(\d{1,2})[./-](\d{4})', text)
    year, month = (found[2], found[1]) if found else re.fullmatch(r'(\d{4})[./-](\d{1,2})', text).groups() \
        if re.fullmatch(r'(\d{4})[./-](\d{1,2})', text) else ('0', '0')
    since = f'{int(year):04}-{int(month):02}'
    if not 1 <= int(month) <= 12 or not '2020-01' <= since <= today.strftime('%Y-%m'):
        raise ValueError
    return since


def payments(since, today=None):
    """Monthly payments from `since` until now, both months included."""
    today = today or date.today()
    return (today.year - int(since[:4])) * 12 + today.month - int(since[5:]) + 1


def fee(cfg, region, service, plan):
    """(price, currency) of a card: the user's own before the known one, without a discount. None when neither is there."""
    own = cfg.get('fee')
    if isinstance(own, (list, tuple)) and len(own) == 2 and type(own[0]) in (int, float) and own[0] >= 0 and own[1] in CURRENCIES:
        return own[0], own[1]
    return known(region, service, plan)


def total(sums, into, rates=None):
    """[(sum, currency)] as one sum in `into`, or one per currency while a rate is missing."""
    each = {}
    for value, unit in sums:
        each[unit] = each.get(unit, 0) + value
    each = {unit: value for unit, value in each.items() if value} or ({into: 0} if each else {})
    if set(each) <= {into}:
        return list((v, k) for k, v in each.items())
    if rates and all(unit in rates for unit in (into, *each)):
        return [(sum(value / rates[unit] for unit, value in each.items()) * rates[into], into)]
    return [(value, unit) for unit, value in each.items()]


def read_rates(opened):
    """{currency: units for one euro} from the European Central Bank. `opened`: collectors._response."""
    with opened(urllib.request.Request(RATES_URL, headers={'User-Agent': 'ClaWus'}), timeout=10) as answer:
        text = answer.read(200_000).decode('utf-8', 'replace')
    rates = {code: float(rate) for code, rate in re.findall(r"""currency=['"]([A-Z]{3})['"] rate=['"](\d+(?:\.\d+)?)['"]""", text)}
    if not rates or not all(rates.values()):
        raise ValueError('no rates')
    return {**rates, 'EUR': 1.0}
