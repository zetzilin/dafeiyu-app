"""Where each player's data lives, and the settings file.

Program files never hold personal data. Everything personal goes to the data folder:
  Windows: %APPDATA%\\Dafeiyu\\    other systems: ~/.dafeiyu/    override: DAFEIYU_HOME
"""
import copy
import json
import os
import shutil
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent

# Every tunable number lives here. (min, max) ranges are enforced on load and save.
DEFAULTS = {
    'language': 'zh',                 # zh | en: prompts, fixed lines and default persona
    'name': '',                       # companion name used in internal prompts; empty = language default
    'self_call': '',                  # how she refers to herself in the launcher; empty = language default
    'ui_language': '',                # launcher language; empty = same as language
    'setup_done': False,              # first-run wizard finished
    'pause_until': '',                # '' | 'forever' | ISO time: no proactive messages / browsing until then
    'model': '',                      # DeepSeek model id; empty = choose at first start
    'chat': {
        'context_messages': 30,       # recent raw messages sent with every request
        'max_bubbles': 5,             # most separate Telegram messages per reply
        'max_reply_tokens': 800,
    },
    'memory': {
        'consolidate_every_rounds': 10,
        'idle_minutes': 60,           # a conversation counts as ended after this gap
        'keep_browse': 40,            # browsing memories kept word for word; older ones become weekly reviews
        'merge_every': 30,            # after this many new chat memories, merge duplicates and archive trivia
        'archive_days': 3,            # archived / merged-away memories are deleted for good after this (0 = keep)
        'chat_days': 30,              # raw chat messages older than this are deleted once consolidated (0 = keep)
    },
    'proactive': {
        'enabled': True,
        'daily_max': 8,
        'min_gap_minutes': 90,
        'quiet_after_chat_minutes': 40,
        'nudge_after_minutes': 240,   # one follow-up when the last proactive message got no reply
        'wake_min_minutes': 25,
        'wake_max_minutes': 50,
        'quiet_from': 1,              # night quiet hours: no messages on her own from 1:00 ...
        'quiet_to': 8,                # ... until 8:00 (same number = off), unless they were chatting just now
    },
    'web': {
        'enabled': True,              # still needs a Tavily key
        'daily_searches': 32,         # Tavily free tier: 1,000/month -> 32 x 31 = 992
        'reads_per_reply': 3,
    },
    'explore': {
        'enabled': True,
        'user_reserve': 6,            # searches always kept for the player's own requests
        'share_per_day': 1,           # finds she may bring up on her own per day (only her 5/5 ones)
        'share_react': True,          # read the player's reply to a share and share less when it falls flat
        'share_cold_chars': 6,        # a reply this short (no question, no excitement) counts as lukewarm
        'share_pause_hours': 24,      # no sharing for this long after a lukewarm reply
        'share_cold_max': 3,          # each level doubles the spacing between shares, up to this many levels
    },
    'games': {
        'enabled': True,              # little games with the player
        'invite_per_day': 1,          # times a day she may invite them when she is bored (0 = only when asked)
    },
    'stickers': {
        'enabled': True,              # she may send a mood sticker now and then
        'every': 4,                   # at least this many replies between two stickers
    },
    'backup': {
        'auto': True,                 # back her up once a day by itself
        'keep': 7,                    # automatic backups kept (manual ones are never deleted)
        'folder': '',                 # empty = <data folder>/backups
    },
    'update': {
        'check': True,                # look for a newer version on GitHub (only tells, never installs)
        'skip': '',                   # a version the player chose to skip
    },
    'deepseek': {
        'warn_below': 5,              # warn when the DeepSeek balance drops below this (CNY)
    },
    'qq': {
        'enabled': False,             # True: she lives on QQ (her own account in the QQ app on this computer); False: Telegram
        'contact': '',                # the player's chat in her QQ (its name as QQ shows it), picked in the launcher
        'nick': '',                   # her QQ nickname, remembered for when QQ's main window is in the tray
    },
}

RANGES = {
    ('chat', 'context_messages'): (6, 80),
    ('chat', 'max_bubbles'): (1, 8),
    ('chat', 'max_reply_tokens'): (200, 2000),
    ('memory', 'consolidate_every_rounds'): (3, 30),
    ('memory', 'idle_minutes'): (10, 360),
    ('memory', 'keep_browse'): (10, 300),
    ('memory', 'merge_every'): (10, 300),
    ('memory', 'archive_days'): (0, 365),
    ('memory', 'chat_days'): (0, 3650),
    ('proactive', 'daily_max'): (0, 20),
    ('proactive', 'min_gap_minutes'): (20, 720),
    ('proactive', 'quiet_after_chat_minutes'): (5, 240),
    ('proactive', 'quiet_from'): (0, 23),
    ('proactive', 'quiet_to'): (0, 23),
    ('proactive', 'nudge_after_minutes'): (30, 1440),
    ('proactive', 'wake_min_minutes'): (5, 180),
    ('proactive', 'wake_max_minutes'): (10, 240),
    ('web', 'daily_searches'): (0, 200),
    ('web', 'reads_per_reply'): (0, 5),
    ('explore', 'user_reserve'): (0, 50),
    ('explore', 'share_per_day'): (0, 5),
    ('explore', 'share_cold_chars'): (1, 30),
    ('explore', 'share_pause_hours'): (0, 168),
    ('explore', 'share_cold_max'): (1, 5),
    ('deepseek', 'warn_below'): (0, 1000),
    ('backup', 'keep'): (1, 60),
    ('stickers', 'every'): (1, 20),
    ('games', 'invite_per_day'): (0, 3),
}
FREE_TIER_DAILY = 32                  # above this a Tavily free key may run out within a month

S = copy.deepcopy(DEFAULTS)           # current settings, read by all engine modules


def data_dir():
    custom = os.environ.get('DAFEIYU_HOME')
    if custom:
        path = Path(custom)
    elif os.name == 'nt' and os.environ.get('APPDATA'):
        path = Path(os.environ['APPDATA']) / 'Dafeiyu'
    else:
        path = Path.home() / '.dafeiyu'
    path.mkdir(parents=True, exist_ok=True)
    for sub in ('logs', 'backups'):
        (path / sub).mkdir(exist_ok=True)
    return path


def db_path():
    return data_dir() / 'chat.sqlite3'


def persona_path():
    return data_dir() / 'persona.md'


def settings_path():
    return data_dir() / 'settings.json'


def _merge(base, extra):
    for key, value in extra.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _merge(base[key], value)
        elif key in base and (type(value) is type(base[key]) or
                              (isinstance(base[key], int) and isinstance(value, int) and not isinstance(value, bool))):
            base[key] = value
    return base


def validate(settings):
    """Clamp numbers into range and fix contradictions. Returns a list of warnings (codes)."""
    warnings = []
    for (section, key), (low, high) in RANGES.items():
        value = settings[section][key]
        if value < low or value > high:
            settings[section][key] = min(high, max(low, value))
            warnings.append('range:' + section + '.' + key)
    p = settings['proactive']
    if p['wake_max_minutes'] < p['wake_min_minutes']:
        p['wake_max_minutes'] = p['wake_min_minutes']
    w, e = settings['web'], settings['explore']
    if e['user_reserve'] > w['daily_searches']:
        e['user_reserve'] = w['daily_searches']
        warnings.append('reserve_above_daily')
    if w['daily_searches'] > FREE_TIER_DAILY:
        warnings.append('above_free_tier')
    if settings['language'] not in ('zh', 'en'):
        settings['language'] = 'zh'
    if settings['ui_language'] not in ('', 'zh', 'en'):
        settings['ui_language'] = ''
    return warnings


def load():
    """Load settings.json into S (creating it with defaults the first time)."""
    global S
    settings = copy.deepcopy(DEFAULTS)
    path = settings_path()
    if path.exists():
        try:
            _merge(settings, json.loads(path.read_text(encoding='utf-8')))
        except (ValueError, OSError):
            shutil.copy(path, path.with_suffix('.broken.json'))   # keep the bad file for the player
    warnings = validate(settings)
    S = settings
    text = json.dumps(S, ensure_ascii=False, indent=2)
    if not path.exists() or path.read_text(encoding='utf-8') != text:
        save()
    return warnings


def save(settings=None):
    global S
    if settings is not None:
        validate(settings)
        S = settings
    tmp = settings_path().with_suffix('.tmp')
    tmp.write_text(json.dumps(S, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(settings_path())


def get(section, key=None):
    return S[section] if key is None else S[section][key]


def ensure_persona():
    """Copy the default persona for the chosen language the first time."""
    path = persona_path()
    if not path.exists():
        shutil.copy(PACKAGE / 'defaults' / ('persona_' + S['language'] + '.md'), path)
    return path


def default_persona(language):
    return (PACKAGE / 'defaults' / ('persona_' + language + '.md')).read_text(encoding='utf-8')
