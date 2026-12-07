"""Is there a newer version on GitHub, and getting it when the player says so.

Nothing is downloaded or installed until the player clicks. The installer is only ever taken from
this repository's release page, and checked against the SHA-256 digest GitHub publishes for it.

Asks GitHub's public API for the latest release of the repository below. While the repository is
private the API answers 404 to everyone else, and this simply finds nothing.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from . import __version__

REPO = 'zetzilin/dafeiyu-app'
RELEASES = 'https://github.com/' + REPO + '/releases'
ASSETS = RELEASES + '/download/'
API = 'https://api.github.com/repos/' + REPO + '/releases/latest'


def _parts(v):
    """'v0.1.10' -> (0, 1, 10). Anything after the numbers (like -beta) sorts before the plain version."""
    m = re.match(r'v?(\d+(?:\.\d+)*)(.*)$', str(v or '').strip())
    if not m:
        return ()
    nums = tuple(int(x) for x in m.group(1).split('.'))
    return nums + ((0,) if m.group(2) else (1,))


def newer(latest, current=__version__):
    a, b = _parts(latest), _parts(current)
    return bool(a) and bool(b) and a > b


def check(timeout=8):
    """{'version', 'url', 'notes'} when GitHub has a newer release than this one, else None. Never raises."""
    try:
        req = urllib.request.Request(API, headers={'Accept': 'application/vnd.github+json',
                                                   'User-Agent': 'Dafeiyu/' + __version__})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode('utf-8'))
    except Exception:                                         # noqa: BLE001 - offline, private repo, rate limit
        return None
    if data.get('draft') or data.get('prerelease'):
        return None
    tag = str(data.get('tag_name') or '')
    if not newer(tag):
        return None
    notes = ' '.join(line.strip(' #*-') for line in str(data.get('body') or '').splitlines() if line.strip())
    url = str(data.get('html_url') or '')
    setup = {}
    for a in data.get('assets') or []:
        name, link = str(a.get('name') or ''), str(a.get('browser_download_url') or '')
        if name.startswith('Dafeiyu-Setup-') and name.endswith('.exe') and link.startswith(ASSETS):
            digest = str(a.get('digest') or '')
            setup = {'name': name, 'link': link, 'size': int(a.get('size') or 0),
                     'sha256': digest[7:].lower() if digest.startswith('sha256:') else ''}
    return {'version': tag.lstrip('v'), 'url': url if url.startswith(RELEASES) else RELEASES,
            'notes': notes[:140] + ('…' if len(notes) > 140 else ''), 'setup': setup}


def installed():
    """True for the installed app (it can update itself); False for the portable zip or source."""
    exe = Path(sys.executable)
    return bool(getattr(sys, 'frozen', False)) and (exe.parent / 'unins000.exe').exists()


def download(setup, progress=lambda pct: None):
    """Fetch the installer to a temp folder and check it. Returns its path. Raises on any problem."""
    link = setup.get('link', '')
    if not link.startswith(ASSETS):
        raise ValueError('not from our release page')
    folder = Path(tempfile.gettempdir()) / 'Dafeiyu-update'
    folder.mkdir(exist_ok=True)
    path = folder / Path(setup['name']).name
    part = path.with_suffix('.part')
    sha = hashlib.sha256()
    req = urllib.request.Request(link, headers={'User-Agent': 'Dafeiyu/' + __version__})
    with urllib.request.urlopen(req, timeout=30) as resp, open(part, 'wb') as f:
        total = setup.get('size') or int(resp.headers.get('Content-Length') or 0)
        done = 0
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            sha.update(chunk)
            done += len(chunk)
            if total:
                progress(min(99, done * 100 // total))
    if setup.get('size') and done != setup['size']:
        part.unlink(missing_ok=True)
        raise ValueError('incomplete download')
    if setup.get('sha256') and sha.hexdigest() != setup['sha256']:
        part.unlink(missing_ok=True)
        raise ValueError('checksum mismatch')
    os.replace(part, path)
    progress(100)
    return path


def run_installer(path):
    """Start the installer silently, detached from this process, writing its own log next to it.
    The caller quits right after; the installer closes the app if it is somehow still open
    (CloseApplications=force), installs over it (her data folder is elsewhere and untouched) and
    opens the new version when done."""
    path = Path(path)
    subprocess.Popen([str(path), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CLOSEAPPLICATIONS',
                      '/LOG=' + str(path.with_suffix('.log'))],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=0x00000008 | 0x00000200,      # detached, own process group
                     close_fds=True, cwd=str(path.parent))
