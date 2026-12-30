"""Finds a newer ClaWus among its GitHub releases, downloads its Setup and starts it.

Nothing is sent but the request itself. While the repository is private GitHub answers 404 to it;
then the GitHub CLI of this computer is asked, if there is one, with the login it already has.
ClaWus never sees that login.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

import collectors

REPO = 'hero-999-dev/ClaWus-AI-Usage-Widget'
PAGE = f'https://github.com/{REPO}/releases/latest'
KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\ClaWus'
MAX_BYTES = 200 * 2**20
_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith('https://'):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url, timeout):
    opener = urllib.request.build_opener(_HttpsOnly(), urllib.request.HTTPSHandler(context=collectors._ssl_ctx()))
    return opener.open(urllib.request.Request(url, headers={
        'User-Agent': 'clawus-widget/' + collectors.VERSION}), timeout=timeout)


def _gh(*args, timeout=30):
    """Output of the GitHub CLI, None without it or when it fails."""
    folders = [str(Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'GitHub CLI')]
    exe = shutil.which('gh.exe' if os.name == 'nt' else 'gh',
                       path=os.pathsep.join(folders + collectors.program_dirs()))
    if not exe:
        return None
    try:
        done = subprocess.run([exe, *args], cwd=str(Path(exe).parent), stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=timeout, creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def numbers(version):
    return tuple(int(n) for n in version.split('.'))


def parse(release, current=collectors.VERSION):
    """{version, name, url, sha256} of a release newer than `current`, else None. A release without
    its Setup or without GitHub's checksum for it is left alone."""
    if not isinstance(release, dict) or release.get('draft') or release.get('prerelease'):
        return None
    tag = re.fullmatch(r'v(\d{1,4}\.\d{1,4}\.\d{1,4})', str(release.get('tag_name')))
    if not tag or numbers(tag[1]) <= numbers(current):
        return None
    name = f'ClaWus-Setup-{tag[1]}.exe'
    for asset in release.get('assets') or []:
        digest = re.fullmatch(r'sha256:([0-9a-f]{64})', str(asset.get('digest')))
        if asset.get('name') == name and digest:
            return dict(version=tag[1], name=name, sha256=digest[1],
                        url=f'https://github.com/{REPO}/releases/download/v{tag[1]}/{name}')
    return None


def latest():
    """The newer release or None. Raises OSError when GitHub cannot be asked."""
    path = f'repos/{REPO}/releases/latest'
    try:
        with _open('https://api.github.com/' + path, 15) as r:
            body = r.read(2**20)
    except urllib.error.HTTPError as error:
        error.close()
        # 404: private repository. 403/429: GitHub's hourly limit for requests without a login.
        body = _gh('api', path) if error.code in (403, 404, 429) else None
        if body is None:
            raise OSError('no release information') from None
    try:
        return parse(json.loads(body))
    except ValueError:
        raise OSError('unreadable release information') from None


def installed_here(folder=None):
    """Whether this running copy is the one the Setup installed, so a Setup may replace it."""
    if sys.platform != 'win32' or not (folder or getattr(sys, 'frozen', False)):
        return False
    import winreg
    folder = Path(folder or Path(sys.executable).parent)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as k:
            place = str(winreg.QueryValueEx(k, 'InstallLocation')[0])
        return (folder / 'Uninstall.exe').is_file() and os.path.samefile(place, folder)
    except OSError:
        return False


def tidy():
    """Remove the Setups that earlier updates left in the temp folder."""
    for old in Path(tempfile.gettempdir()).glob('ClaWus-update-*'):
        shutil.rmtree(old, ignore_errors=True)


def download(info):
    """The Setup of `info` in a new temp folder, its checksum compared. Raises OSError."""
    folder = Path(tempfile.mkdtemp(prefix='ClaWus-update-'))
    setup = folder / info['name']
    try:
        try:
            with _open(info['url'], 60) as r, open(setup, 'wb') as f:
                size = 0
                while block := r.read(2**18):
                    size += len(block)
                    if size > MAX_BYTES:
                        raise OSError('the download is too big')
                    f.write(block)
        except urllib.error.HTTPError as error:
            error.close()
            if error.code != 404 or _gh('release', 'download', 'v' + info['version'], '--repo', REPO, '--pattern',
                                        info['name'], '--dir', str(folder), '--clobber', timeout=600) is None:
                raise OSError('download failed') from None
        with open(setup, 'rb') as f:
            if hashlib.file_digest(f, 'sha256').hexdigest() != info['sha256']:
                raise OSError('the checksum does not match')
        return setup
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def start(setup):
    """Run the Setup unattended: it closes ClaWus, replaces it in place and starts it again."""
    subprocess.Popen([str(setup), '/S', '/RESTART'], cwd=str(Path(setup).parent), close_fds=True,
                     env={**collectors.own_environment(), 'PYINSTALLER_RESET_ENVIRONMENT': '1'})
