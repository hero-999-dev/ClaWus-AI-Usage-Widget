"""Imported by every test that uses widget: settings.json, the debug log and the Claude snapshot are ones
in a temp folder, never the user's."""
import atexit
import os
import shutil
import tempfile
from pathlib import Path

import collectors
import widget

widget.HERE = Path(tempfile.mkdtemp(prefix='clawus-tests-'))
collectors.__file__ = str(widget.HERE / 'collectors.py')      # _app_dir() is its folder
for name, _usual, _file in collectors.FOLDERS.values():
    os.environ.pop(name, None)
collectors._cursor_own = lambda *_: None                         # nor the user's own sign-in to Cursor
copilot_live, collectors._copilot_live = collectors._copilot_live, lambda *_: None                        # nor their Copilot program
plan_logins = dict(collectors._PLAN_LOGINS)
collectors._PLAN_LOGINS.update(opencode=lambda _folder: None, hermes=lambda _folder: None)     # nor OpenCode's and Hermes'
signed, widget.cursor_login.signed = widget.cursor_login.signed, lambda *_: False
atexit.register(shutil.rmtree, widget.HERE, True)
