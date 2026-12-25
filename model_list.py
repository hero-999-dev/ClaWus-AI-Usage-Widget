"""Which models each AI tool on this computer offers, for Pixel AI Orchestra.

Codex and Mistral Vibe keep their list in a file. Antigravity's agy and Cursor's agent print theirs with
their own login ("models"; no model is called). Claude Code keeps no list, so its row holds the models that
answered lately, and says so: 'used' instead of 'list'. Only model names are passed on.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import collectors
import office_bridge

ASK_EVERY = 6 * 3600                # agy and agent take seconds and use the network
RETRY = 1800                        # after no answer
_FILES, _TAIL = 60, 256 * 1024      # how much of Claude's logs is looked at
_known = {}                         # {provider: {'at', 'from', 'ids'}}
_asked = {}                         # {provider: when to ask again}
_lock = threading.Lock()


def codex():
    home = Path(os.environ.get('CODEX_HOME') or collectors.HOME / '.codex')
    rows = json.loads((home / 'models_cache.json').read_text(encoding='utf-8')).get('models') or []
    return [r['slug'] for r in rows if r.get('slug') and r.get('visibility') != 'hide']


def mistral():
    """One list per account that was signed in; the newest is the current one."""
    lists = json.loads((collectors.HOME / '.vibe' / 'model_catalog_cache.json').read_text(encoding='utf-8'))
    newest = max(lists.values(), key=lambda v: v.get('stored_at_timestamp') or 0)
    return [m['id'] for m in newest['payload']['models'] if m.get('id')]


def claude():
    base = Path(os.environ.get('CLAUDE_CONFIG_DIR') or collectors.HOME / '.claude') / 'projects'
    files = []
    for path in base.rglob('*.jsonl'):
        try:
            files.append((path.stat().st_mtime, path))
        except OSError:
            pass
    found = {}
    for _at, path in sorted(files, reverse=True)[:_FILES]:
        try:
            with open(path, 'rb') as f:
                f.seek(max(0, f.seek(0, 2) - _TAIL))
                lines = f.read(_TAIL).split(b'\n')
        except OSError:
            continue
        for line in reversed(lines):
            if b'"model":"claude-' not in line:
                continue
            try:
                d = json.loads(line)
                if d.get('type') == 'assistant':
                    found[d['message']['model']] = True
            except (ValueError, KeyError, TypeError, AttributeError):
                pass
    return list(found)


def _ask(names, folders):
    """What "<program> models" prints. Real programs from absolute folders only, never a shell script."""
    where = os.pathsep.join(collectors.program_dirs() + [str(f) for f in folders])
    for name in names:
        binary = shutil.which(name + ('.exe' if os.name == 'nt' else ''), path=where)
        if binary and os.path.isabs(binary):
            out, code = collectors._run([binary, 'models'], 25, str(Path(binary).parent))
            if not code and len(out) < 512 * 1024:
                return re.sub(r'\x1b\[[\d;]*m', '', out.decode('utf-8', 'replace'))
    return ''


def google():
    local = Path(os.environ.get('LOCALAPPDATA') or collectors.HOME)
    text = _ask(['agy'], [local / 'agy' / 'bin', collectors.HOME / '.local' / 'bin'])
    return re.findall(r'^([a-z0-9][\w.-]*)\t', text, re.M)


def cursor():
    text = _ask(['cursor-agent', 'agent'], [collectors.HOME / '.local' / 'bin'])
    if 'logged in with cursor.com' not in text:      # "agent" can belong to another account, or another program
        return []
    return [m for m in re.findall(r'^ +[-*] ([a-z0-9][\w.-]*)', text, re.M) if m != 'default']


READERS = {'claude': claude, 'codex': codex, 'mistral': mistral, 'google': google, 'cursor': cursor}


def read(enabled):
    """{provider: {'at', 'from', 'ids'}} of the services that are switched on. Slow: not for the UI thread."""
    with _lock:
        for name, reader in READERS.items():
            if not enabled.get(name, True) or time.time() < _asked.get(name, 0):
                continue
            try:
                ids = reader()
            except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
                if not isinstance(exc, FileNotFoundError):
                    collectors._dbg(f'models {name}: {type(exc).__name__}')
                ids = []
            programs = name in ('google', 'cursor')
            _asked[name] = time.time() + (ASK_EVERY if programs and ids else RETRY if programs else 3600)
            if ids:
                _known[name] = {'at': int(time.time() * 1000), 'from': 'used' if name == 'claude' else 'list', 'ids': ids}
        return {k: v for k, v in _known.items() if enabled.get(k, True)}


def share(enabled, filename=None):
    """Put the lists beside the limits in the file that Orchestra reads."""
    return office_bridge.publish_models(read(enabled), filename)
