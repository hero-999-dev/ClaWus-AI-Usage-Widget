"""What tokens would cost at the public API prices, in US dollars. An estimate: a subscription is not billed per token.

The prices are the standard ones of the makers' own pages, read on the day in READ. Not in them: fast or
priority service, batches, regional surcharges, tools. A model without a known price gives None, never a guess.
"""
import re

READ = '2026-12-30'
# {model: (input, cache write, cache write for an hour or longer, cache read, output)} per million tokens
_CLAUDE = {
    'claude-fable-5-2': (8, 10, 16, .2, 40), 'claude-mythos-5-2': (8, 10, 16, .2, 40),
    'claude-fable-5-1': (10, 12.5, 20, .25, 50), 'claude-mythos-5-1': (10, 12.5, 20, .25, 50),
    'claude-fable-5': (10, 12.5, 20, 1, 50), 'claude-mythos-5': (10, 12.5, 20, 1, 50),
    **dict.fromkeys(('claude-opus-5-6', 'claude-opus-5-5'), (4, 5, 8, .2, 20)),
    **dict.fromkeys(('claude-opus-5', 'claude-opus-4-8', 'claude-opus-4-7', 'claude-opus-4-6', 'claude-opus-4-5'),
                    (5, 6.25, 10, .5, 25)),
    **dict.fromkeys(('claude-opus-4-1', 'claude-opus-4'), (15, 18.75, 30, 1.5, 75)),
    **dict.fromkeys(('claude-sonnet-5-6', 'claude-sonnet-5-5'), (2, 2.5, 4, .1, 10)),
    'claude-sonnet-5': (2, 2.5, 4, .2, 10),
    **dict.fromkeys(('claude-sonnet-4-6', 'claude-sonnet-4-5', 'claude-sonnet-4'), (3, 3.75, 6, .3, 15)),
    'claude-haiku-5-5': (.1, .125, .2, .01, .5), 'claude-haiku-4-5': (1, 1.25, 2, .1, 5)}
_OPENAI = {
    **dict.fromkeys(('gpt-6.3-astra', 'gpt-6.2-astra'), (8, 10, 20, .4, 40)),
    'gpt-6-astra': (10, 12.5, 25, 1, 50),
    **dict.fromkeys(('gpt-6.2-sol', 'gpt-6.1-sol'), (2, 2.5, 5, .1, 10)),
    'gpt-6-sol': (2, 2.5, 5, .2, 10), 'gpt-6.1-terra': (1, 1.25, 2.5, .05, 5),
    'gpt-6-luna': (.1, .125, .25, .01, .5), 'gpt-5.6-sol': (5, 6.25, 12.5, .5, 30),
    'gpt-5.6-terra': (2, 2.5, 5, .2, 12), 'gpt-5.6-luna': (.2, .25, .5, .02, 1.2)}
# makers that name no price for writing to the cache: it is plain input. Mistral names none for reading it
# back either in some models: that is plain input too.
_PLAIN = {
    'gpt-5.5': (5, .5, 30), 'gpt-5.4': (2.5, .25, 15), 'gpt-5.4-mini': (.75, .075, 4.5), 'gpt-5.4-nano': (.2, .02, 1.25),
    'gpt-5.2': (1.75, .175, 14), 'gpt-5.1': (1.25, .125, 10),
    'gemini-4-carbon': (4, .2, 20), 'gemini-4-neon': (3, .15, 15), 'gemini-4-hydrogen': (1.5, .075, 7.5),
    'grok-4.7': (2, .5, 6), 'grok-4.6': (2, .5, 6), 'grok-4.5': (2, .3, 6), 'grok-4.3': (1.25, .2, 2.5),
    **dict.fromkeys(('glm-5.4', 'glm-5.3', 'glm-5.2', 'glm-5.1'), (1.4, .26, 4.4)),
    'mistral-large-4.0': (.7, .07, 2.1), 'mistral-large-latest': (.7, .07, 2.1), 'mistral-medium-3.5': (1.5, 1.5, 7.5),
    'mistral-medium-latest': (1.5, 1.5, 7.5), 'mistral-small-4.0': (.15, .15, .6), 'mistral-small-latest': (.15, .15, .6),
    'mistral-5.0-flash': (.21, .025, .6), 'mistral-5-flash': (.21, .025, .6),
    'mistral-5.0-nano': (.105, .0125, .3), 'mistral-5-nano': (.105, .0125, .3),
    'glm-5.3-flash': (.15, .03, .5), 'glm-5': (1, .2, 3.2), 'glm-4.7': (.6, .11, 2.2), 'glm-4.6': (.6, .11, 2.2)}
PRICES = {**_CLAUDE, **_OPENAI, **{k: (i, i, i, c, o) for k, (i, c, o) in _PLAIN.items()}}
STEPS = (100_000, 200_000, 272_000)     # prompts longer than one of these can cost more
_EFFORT = re.compile(r'-(?:none|minimal|low|medium|high|xhigh|max|thinking|fast)$')


def _known(model):
    """The name in PRICES. Tools add the effort to it, and some write 5-3 where the maker writes 5.3."""
    name = (model or '').lower().removeprefix('zai-')
    while True:
        dotted = re.sub(r'(?<=\d)-(?=\d)', '.', name)
        found = next((n for n in (name, dotted, re.sub(r'(?<=\d)\.(?=\d)', '-', name)) if n in PRICES), None)
        if found or not _EFFORT.search(name):
            return found
        name = _EFFORT.sub('', name)


def _longer(name, step):
    """(factor of the input, of the output) for a prompt longer than the first `step` of STEPS."""
    if name == 'claude-haiku-5-5':
        return (5, 5) if step >= 1 else (1, 1)
    if name.startswith('grok-'):
        return (2, 2) if step >= 2 else (1, 1)
    if re.match(r'gpt-(?:6|5\.[456](?!-mini|-nano))', name):
        return (2, 1.5) if step >= 3 else (1, 1)
    return 1, 1


def cost(model, given, short, long, cached, out, step=0):
    """Dollars for these tokens, or None without a price. `given` holds the cache writes `short` and `long` too."""
    name = _known(model)
    if not name:
        return None
    p, (a, b) = PRICES[name], _longer(name, step)
    return (a * (max(0, given - short - long) * p[0] + short * p[1] + long * p[2] + cached * p[3]) + b * out * p[4]) / 1e6
