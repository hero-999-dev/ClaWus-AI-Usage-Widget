"""Sign-in through a service's own program: Claude Code, Codex, Mistral Vibe, agy, Copilot, OpenCode, Hermes or Grok.

ClaWus only starts the program's documented sign-in command in a console window of its own. The program opens the
browser and keeps the sign-in where it always does; ClaWus neither sees the password nor stores anything here.
"""
import os
import subprocess
import threading
from pathlib import Path

import collectors

# service: (its program, the sign-in command, where to get the program)
PROGRAMS = {
    'claude': ('Claude Code', ('auth', 'login'), 'https://code.claude.com/docs/en/setup'),
    'codex': ('Codex', ('login',), 'https://developers.openai.com/codex/cli'),
    'mistral': ('Mistral Vibe', ('--setup',), 'https://github.com/mistralai/mistral-vibe'),
    'antigravity': ('agy', ('login',), 'https://antigravity.google/docs/install/?tab=cli'),
    'copilot': ('Copilot CLI', ('login',), 'https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/install-copilot-cli'),
    'opencode': ('OpenCode', ('auth', 'login'), 'https://opencode.ai/docs/'),
    'hermes': ('Hermes', ('auth', 'add', 'nous', '--type', 'oauth'), 'https://hermes-agent.nousresearch.com/docs/'),
    'grok': ('Grok', ('login',), 'https://x.ai/cli'),
}

_running = {}                # service -> its open sign-in
_failed = set()              # services whose last sign-in ended without success
_lock = threading.Lock()


def state(key):
    """'waiting', 'failed' or ''."""
    return 'waiting' if key in _running else 'failed' if key in _failed else ''


def start(key, done=lambda: None):
    """Open the sign-in. `done` is called in the background when its window has closed, not after cancel()."""
    with _lock:
        if key in _running:
            return
        _failed.discard(key)
        binary, env = collectors.program(key), collectors.account_environment(key)
        try:
            if not binary:
                raise FileNotFoundError(key)
            if env:                                      # a new account's folder
                collectors.login_folder(key).mkdir(parents=True, exist_ok=True)
            proc = subprocess.Popen([binary, *PROGRAMS[collectors.base(key)][1]], cwd=str(Path.home()), env=env,
                                    creationflags=getattr(subprocess, 'CREATE_NEW_CONSOLE', 0))
        except OSError as exc:
            collectors._dbg(f'{key} sign-in: {type(exc).__name__}')
            _failed.add(key)
            return
        _running[key] = proc
    threading.Thread(target=_wait, args=(key, proc, done), daemon=True).start()


def _wait(key, proc, done):
    code = proc.wait()
    with _lock:
        if _running.get(key) is not proc:                # cancelled
            return
        del _running[key]
        if code:
            _failed.add(key)
    done()


def cancel(key):
    """Close the sign-in's window, with the programs it started."""
    with _lock:
        proc = _running.pop(key, None)
        _failed.discard(key)
    if proc and proc.poll() is None:
        if os.name == 'nt':
            subprocess.Popen(['taskkill', '/PID', str(proc.pid), '/T', '/F'], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            proc.kill()
