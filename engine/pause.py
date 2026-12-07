"""Pause = no proactive messages and no self-browsing. She still answers. Settings stay untouched.

Stored as config.S['pause_until']: '' (not paused), 'forever', or an ISO time that expires by itself.
"""
import re
from datetime import timedelta

from . import config, memory

MAX_DAYS = 30


def until():
    """None if not paused, 'forever', or the datetime it ends. Expired pauses are cleared."""
    value = config.S.get('pause_until') or ''
    if not value:
        return None
    if value == 'forever':
        return 'forever'
    end = memory.parse(value)
    if not end or end <= memory.now():
        clear()
        return None
    return end


def active():
    return until() is not None


def set_for(minutes=None):
    """minutes=None pauses until resumed."""
    if minutes is None:
        config.S['pause_until'] = 'forever'
    else:
        minutes = max(1, min(MAX_DAYS * 1440, int(minutes)))
        config.S['pause_until'] = memory.iso(memory.now() + timedelta(minutes=minutes))
    config.save()
    return until()


def clear():
    if config.S.get('pause_until'):
        config.S['pause_until'] = ''
        config.save()


def parse_duration(text):
    """'3h', '2d', '30m', '2天', '3小时', '30分钟' -> minutes; '' -> None (until resumed); bad -> -1."""
    text = (text or '').strip().lower()
    if not text:
        return None
    m = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(m|min|分钟|分|h|hr|小时|时|d|day|days|天)?', text)
    if not m:
        return -1
    n, unit = float(m.group(1)), m.group(2) or 'h'
    factor = 1 if unit in ('m', 'min', '分钟', '分') else 60 if unit in ('h', 'hr', '小时', '时') else 1440
    return int(n * factor) if n > 0 else -1
