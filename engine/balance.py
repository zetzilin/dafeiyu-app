"""DeepSeek balance (GET https://api.deepseek.com/user/balance) and today's spending.

Spending is measured, not estimated from a price list: the first balance seen each day is the
baseline, and spent = baseline + top-ups since then - current balance. A jump up is a top-up.
"""
import json
import threading
import time
import urllib.error
import urllib.request

from . import config, memory

CACHE_SECONDS = 600
_lock = threading.Lock()
_cache = {'at': 0, 'data': None}


def _fetch(key):
    req = urllib.request.Request('https://api.deepseek.com/user/balance',
                                 headers={'Authorization': 'Bearer ' + key, 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.load(resp)
    infos = data.get('balance_infos') or []
    info = next((i for i in infos if i.get('currency') == 'CNY'), infos[0] if infos else None)
    if not info:
        return None
    return {'available': bool(data.get('is_available', True)), 'currency': info.get('currency', 'CNY'),
            'total': float(info.get('total_balance') or 0)}


def _track(total):
    """Update the daily baseline file and return today's spending."""
    path = config.data_dir() / 'balance.json'
    today = memory.now().strftime('%Y-%m-%d')
    try:
        state = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        state = {}
    if state.get('date') != today:
        state = {'date': today, 'start': total, 'topups': 0.0, 'last': total}
    elif total > state.get('last', total) + 0.001:
        state['topups'] = state.get('topups', 0.0) + (total - state['last'])
    state['last'] = total
    path.write_text(json.dumps(state), encoding='utf-8')
    return max(0.0, state['start'] + state.get('topups', 0.0) - total)


def get(key, force=False):
    """{'available', 'currency', 'total', 'spent_today', 'low'} or None. Cached for 10 minutes."""
    if not key:
        return None
    with _lock:
        if not force and _cache['data'] and time.time() - _cache['at'] < CACHE_SECONDS:
            data = dict(_cache['data'])
        else:
            try:
                data = _fetch(key)
            except (urllib.error.URLError, TimeoutError, OSError, ValueError):
                data = None
            if data is None:
                return dict(_cache['data']) if _cache['data'] else None
            data['spent_today'] = round(_track(data['total']), 2)
            _cache.update(at=time.time(), data=dict(data))
    data['low'] = (not data['available']) or data['total'] < config.get('deepseek', 'warn_below')
    return data


def forget():
    with _lock:
        _cache.update(at=0, data=None)
