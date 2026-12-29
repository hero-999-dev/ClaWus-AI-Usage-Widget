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

state = ''                  # '' | 'waiting' | 'failed' | 'store'
_run = None                 # the sign-in that counts; an older one is dropped
_lock = threading.Lock()
_kept = None                # is a token kept? None: look again


def _vault():
    import api_usage
    return api_usage


def token():
    """The kept token, or None."""
    try:
        api = _vault()
        ring, text = api._ring(), ''
        for n in range(PARTS):
            part = ring.get_password(f'{NAME}{n}', 'cursor')
            if not part:
                break
            text += part
        return api.unseal('cursor sign-in', text) if text else None
    except Exception:
        return None


def signed():
    """Is a sign-in kept? Remembered, because the cards ask often and Windows answers slowly."""
    global _kept
    if _kept is None:
        _kept = bool(token())
    return _kept


def _drop():
    global _kept
    _kept = None
    ring = _vault()._ring()
    for n in range(PARTS):
        if ring.get_password(f'{NAME}{n}', 'cursor') is not None:
            ring.delete_password(f'{NAME}{n}', 'cursor')


def _keep(value):
    global _kept
    api = _vault()
    text = api.seal('cursor sign-in', value)
    if len(text) > PART * PARTS:
        raise ValueError('too long')
    _drop()
    ring = api._ring()
    try:
        for n in range(0, len(text), PART):
            ring.set_password(f'{NAME}{n // PART}', 'cursor', text[n:n + PART])
    except Exception:
        _drop()
        raise
    _kept = None                                         # a look in between saw only a part


def sign_out():
    """Forget the sign-in on this computer. False if Windows would not delete it."""
    global state, _run
    with _lock:
        _run, state = None, ''
        try:
            _drop()
            return True
        except Exception as exc:
            collectors._dbg(f'cursor sign-in: not deleted: {type(exc).__name__}')
            state = 'store'
            return False


def cancel():
    global state, _run
    with _lock:
        _run, state = None, ''


def start(done=lambda: None):
    """Open Cursor's page in the browser and wait for it in the background. `done` is called at the end."""
    global state, _run
    verifier = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    name = str(uuid.uuid4())
    with _lock:
        _run, state = name, 'waiting'
    webbrowser.open(f'{PAGE}?challenge={challenge}&uuid={name}&mode=login')
    threading.Thread(target=_wait, args=(name, verifier, done), daemon=True).start()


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


def _wait(name, verifier, done):
    global state, _run
    end, value, wrong = time.monotonic() + WAIT, None, 'failed'
    try:
        while not value and _run == name and time.monotonic() < end:
            time.sleep(PAUSE)
            value = _ask(name, verifier)
    except Exception as exc:                             # never its text: the address holds the secret
        collectors._dbg(f'cursor sign-in: {type(exc).__name__} {getattr(exc, "code", "")}')
    with _lock:
        if _run != name:                                 # cancelled, or begun again
            return
        if value:
            try:
                _keep(value)
                wrong = ''
            except Exception as exc:
                collectors._dbg(f'cursor sign-in: not kept: {type(exc).__name__}')
                wrong = 'store'
        _run, state = None, wrong
    done()
