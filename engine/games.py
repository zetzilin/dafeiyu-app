"""Little games she plays with the player: word chain, riddles, twenty questions, trivia, story chain.

The program decides: when a game starts (the player asks, /game, or now and then she invites them when
she is bored), which game, and when it is over for sure (no reply for a while, too many rounds).
The model only plays: it writes each move, keeps secrets (the answer, the score) in [[note: ...]],
and says [[game over]] when the game ends in the chat. The tags are removed before anything is sent.
"""
import json
import random
import re
from datetime import timedelta

from . import config, lang, memory

GAMES = ('idiom', 'riddle', 'twenty', 'quiz', 'story')
IDLE_MINUTES = 30              # a game nobody touched for this long is over
INVITE_HOURS = 6               # an invitation nobody answered expires
MAX_ROUNDS = 60
INVITE_CHANCE = 0.35           # chance that an allowed wake-up becomes an invitation
REST_HOURS = 12                # no invitation this soon after a game
DECLINED_HOURS = 48            # ...or after they said no

_TAG = re.compile(r'\[\[\s*(note|game over|declined)\s*:?\s*(.*?)\]\]', re.I | re.S)


def _get(db, name):
    try:
        return json.loads(memory._setting(db, name) or '{}')
    except ValueError:
        return {}


def _put(db, name, value):
    memory._save(db, name, json.dumps(value, ensure_ascii=False))
    db.commit()


def enabled():
    return bool(config.get('games', 'enabled'))


def current(db, at=None):
    """The game going on now ({'id', 'state': 'invited'|'on', 'round', 'note', ...}) or None."""
    game = _get(db, 'game')
    if not game.get('id'):
        return None
    at = at or memory.now()
    last = memory.parse(game.get('last'))
    limit = timedelta(hours=INVITE_HOURS) if game.get('state') == 'invited' else timedelta(minutes=IDLE_MINUTES)
    if not last or at - last > limit or game.get('round', 0) >= MAX_ROUNDS:
        end(db, at, quietly=True)
        return None
    return game


def start(db, gid, state='on', at=None):
    at = at or memory.now()
    game = {'id': gid, 'state': state, 'round': 0, 'note': '', 'since': memory.iso(at), 'last': memory.iso(at)}
    _put(db, 'game', game)
    log = _get(db, 'game_log')
    log['last_id'] = gid
    if state == 'invited':
        log['last_invite'] = memory.iso(at)
    _put(db, 'game_log', log)
    return game


def end(db, at=None, declined=False, quietly=False):
    at = at or memory.now()
    log = _get(db, 'game_log')
    log['last_end'] = memory.iso(at)
    if declined:
        log['declined_at'] = memory.iso(at)
    _put(db, 'game_log', log)
    _put(db, 'game', {})


def pick(db):
    last = _get(db, 'game_log').get('last_id')
    return random.choice([g for g in GAMES if g != last] or list(GAMES))


def name(gid):
    return lang.T.GAMES[gid][0]


# ---------- the player asks ----------

def asked(text):
    """Which game the player asks for: a game id, 'any', or None."""
    low = text.lower()
    for gid in GAMES:
        if any(word in low for word in lang.T.GAME_WORDS[gid]):
            return gid
    if any(word in low for word in lang.T.GAME_ANY):
        return 'any'
    return None


# ---------- she is bored ----------

def invite_due(db, at=None):
    """Should this wake-up be an invitation? Decided here, never by the model."""
    per_day = config.get('games', 'invite_per_day')
    if not enabled() or per_day <= 0 or current(db, at):
        return False
    at = at or memory.now()
    log = _get(db, 'game_log')
    for key, hours in (('last_end', REST_HOURS), ('declined_at', DECLINED_HOURS), ('last_invite', 24 / per_day)):
        t = memory.parse(log.get(key))
        if t and at - t < timedelta(hours=hours):
            return False
    return random.random() < INVITE_CHANCE


# ---------- prompts and replies ----------

def prompt(game, asked_now=False):
    """The line added to her instructions while a game is on (or offered)."""
    title, rules = lang.T.GAMES[game['id']]
    note = lang.fill(lang.T.GAME_NOTE, note=game['note']) if game.get('note') else ''
    if game['state'] == 'invited':
        return lang.fill(lang.T.GAME_INVITED, name=title, rules=rules, note=note)
    template = lang.T.GAME_START if asked_now else lang.T.GAME_ON
    return lang.fill(template, name=title, rules=rules, note=note, round=game.get('round', 0) + 1)


def invite_prompt(gid):
    title, rules = lang.T.GAMES[gid]
    return lang.fill(lang.T.GAME_INVITE, name=title, rules=rules)


def invited(db, gid, text, at=None):
    """She just sent an invitation (maybe with the first riddle): remember it. Returns the clean text."""
    clean, note, _, _ = split(text)
    game = start(db, gid, 'invited', at)
    if note:
        game['note'] = note
        _put(db, 'game', game)
    return clean


def split(text):
    """Remove the game tags. Returns (clean text, note or None, over, declined)."""
    note, over, declined = None, False, False
    for kind, value in _TAG.findall(text):
        kind = kind.lower()
        if kind == 'note':
            note = value.strip()[:600]
        elif kind == 'game over':
            over = True
        else:
            declined = over = True
    clean = _TAG.sub('', text)
    clean = re.sub(r'[ \t]+\n', '\n', clean).strip()
    return clean, note, over, declined


def after(db, text, at=None):
    """Apply what her move said to the saved game. Returns (clean text, 'over' | 'declined' | None)."""
    clean, note, over, declined = split(text)
    game = _get(db, 'game')
    if not game.get('id'):
        return clean, None
    at = at or memory.now()
    if over:
        end(db, at, declined=declined and game.get('state') == 'invited')
        return clean, 'declined' if declined else 'over'
    game.update(state='on', round=game.get('round', 0) + 1, last=memory.iso(at))
    if note is not None:
        game['note'] = note
    _put(db, 'game', game)
    return clean, None
