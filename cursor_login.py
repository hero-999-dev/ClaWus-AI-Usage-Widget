"""ClaWus's own sign-in to Cursor, for reading the usage of an account whose sign-in Cursor keeps locked.

The user signs in on cursor.com in their own browser and confirms it there; ClaWus never sees the password. It sends
the hash of a secret made for this one sign-in, then asks Cursor with the secret itself whether it was confirmed.
What Cursor answers with is a sign-in of its own: the one of the Cursor program is neither read nor changed.
Only the access token is kept, encrypted for this Windows user. When it ends, the card asks again.
"""
import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser

import collectors

PAGE = 'https://cursor.com/loginDeepControl'
POLL = 'https://api2.cursor.sh/auth/poll'
NAME = 'ClaWus Cursor '     # and the number of the part: the Credential Manager holds 1280 characters in one entry
PART, PARTS = 1000, 4
WAIT, PAUSE = 300, 2        # seconds: how long the browser may take, and between two questions

# Every account ('cursor', 'cursor-2', …) has its own, by its key.
_states = {}                # 'waiting' | 'failed' | 'store'
_runs = {}                  # the sign-in that counts; an older one is dropped
_kept = {}                  # is a token kept? missing: look again
_lock = threading.Lock()


def state(key='cursor'):
    """'' | 'waiting' | 'failed' | 'store'"""
    return _states.get(key, '')


def _entry(key, n):
    _, _, number = key.partition('-')
    return f'{NAME}{number}-{n}' if number else f'{NAME}{n}'


def _vault():
    import api_usage
    return api_usage


def token(key='cursor'):
    """The kept token, or None."""
    try:
        api = _vault()
        ring, text = api._ring(), ''
        for n in range(PARTS):
            part = ring.get_password(_entry(key, n), 'cursor')
            if not part:
                break
            text += part
        return api.unseal(key + ' sign-in', text) if text else None
    except Exception:
        return None


def signed(key='cursor'):
    """Is a sign-in kept? Remembered, because the cards ask often and Windows answers slowly."""
    if key not in _kept:
        _kept[key] = bool(token(key))
    return _kept[key]


def _drop(key):
    _kept.pop(key, None)
    ring = _vault()._ring()
    for n in range(PARTS):
        if ring.get_password(_entry(key, n), 'cursor') is not None:
            ring.delete_password(_entry(key, n), 'cursor')


def _keep(key, value):
    api = _vault()
    text = api.seal(key + ' sign-in', value)
    if len(text) > PART * PARTS:
        raise ValueError('too long')
    _drop(key)
    ring = api._ring()
    try:
        for n in range(0, len(text), PART):
            ring.set_password(_entry(key, n // PART), 'cursor', text[n:n + PART])
    except Exception:
        _drop(key)
        raise
    _kept.pop(key, None)                                 # a look in between saw only a part


def sign_out(key='cursor'):
    """Forget the sign-in on this computer. False if Windows would not delete it."""
    with _lock:
        _runs.pop(key, None)
        _states.pop(key, None)
        try:
            _drop(key)
            return True
        except Exception as exc:
            collectors._dbg(f'{key} sign-in: not deleted: {type(exc).__name__}')
            _states[key] = 'store'
            return False


def cancel(key='cursor'):
    with _lock:
        _runs.pop(key, None)
        _states.pop(key, None)


def start(done=lambda: None, key='cursor'):
    """Open Cursor's page in the browser and wait for it in the background. `done` is called at the end."""
    verifier = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    name = str(uuid.uuid4())
    with _lock:
        _runs[key], _states[key] = name, 'waiting'
    webbrowser.open(f'{PAGE}?challenge={challenge}&uuid={name}&mode=login')
    threading.Thread(target=_wait, args=(name, verifier, done, key), daemon=True).start()


def _ask(name, verifier):
    """The token, or None while the browser is not done."""
    req = urllib.request.Request(f'{POLL}?uuid={name}&verifier={verifier}',
                                 headers={'Accept': 'application/json', 'User-Agent': 'clawus-widget/' + collectors.VERSION})
    try:
        with collectors._response(req, 15) as answer:
            found = json.loads(answer.read(256_000))
    except urllib.error.HTTPError as exc:
        if exc.code == 404 or exc.code == 429 or exc.code >= 500:
            return None
        raise
    except OSError:                                      # offline for a moment
        return None
    value = found.get('accessToken') if isinstance(found, dict) else None
    if not (isinstance(value, str) and 16 <= len(value) <= 16384 and value.isascii() and all(32 < ord(c) < 127 for c in value)):
        raise ValueError('no token')
    return value


def _wait(name, verifier, done, key='cursor'):
    end, value, wrong = time.monotonic() + WAIT, None, 'failed'
    try:
        while not value and _runs.get(key) == name and time.monotonic() < end:
            time.sleep(PAUSE)
            value = _ask(name, verifier)
    except Exception as exc:                             # never its text: the address holds the secret
        collectors._dbg(f'{key} sign-in: {type(exc).__name__} {getattr(exc, "code", "")}')
    with _lock:
        if _runs.get(key) != name:                       # cancelled, or begun again
            return
        if value:
            try:
                _keep(key, value)
                wrong = ''
            except Exception as exc:
                collectors._dbg(f'{key} sign-in: not kept: {type(exc).__name__}')
                wrong = 'store'
        del _runs[key]
        _states[key] = wrong
    done()
