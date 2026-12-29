"""Imported by every test that uses widget: settings.json, the debug log and the Claude snapshot are ones
in a temp folder, never the user's."""
import atexit
import shutil
import tempfile
from pathlib import Path

import collectors
import widget

widget.HERE = Path(tempfile.mkdtemp(prefix='clawus-tests-'))
collectors.__file__ = str(widget.HERE / 'collectors.py')      # _app_dir() is its folder
collectors._cursor_own = lambda: None                         # nor the user's own sign-in to Cursor
signed, widget.cursor_login.signed = widget.cursor_login.signed, lambda: False
atexit.register(shutil.rmtree, widget.HERE, True)
