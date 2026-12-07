"""Is there a newer version on GitHub? Only tells; downloading stays the player's choice.

Asks GitHub's public API for the latest release of the repository below. While the repository is
private the API answers 404 to everyone else, and this simply finds nothing.
"""
import json
import re
import urllib.request

from . import __version__

REPO = 'zetzilin/dafeiyu-app'
RELEASES = 'https://github.com/' + REPO + '/releases'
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
    return {'version': tag.lstrip('v'), 'url': url if url.startswith(RELEASES) else RELEASES,
            'notes': notes[:140] + ('…' if len(notes) > 140 else '')}
