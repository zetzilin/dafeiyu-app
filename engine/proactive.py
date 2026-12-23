"""Proactive messaging: the companion wakes up now and then and decides whether to reach out.

No tools yet: she can only continue topics, follow up on promises or just poke the user.
Hard rules live here (cheap, no model call); the model only decides when allowed.
"""
import random
from datetime import timedelta

from . import config, explore, games, lang, memory, pause, stickers, style
from .lang import fill

FIRST_WAKE_MINUTES = 10        # after start
NIGHT_AWAKE_MINUTES = 90       # at night she may still reach out if they talked within this time (still up)
# After two messages with no reply she does not give up: she waits longer and longer, then tries again
# with something new (they may have been asleep or busy and simply forgot). Hours after the last one.
MISSED_BACKOFF_HOURS = (8, 24)  # 3rd message 8 h after the 2nd, then at most one a day until they reply


def _p(key):
    return config.get('proactive', key)


def _t(db, name):
    return memory.parse(memory._setting(db, name))


def schedule_next(db, at, first=False):
    minutes = FIRST_WAKE_MINUTES if first else random.randint(_p('wake_min_minutes'), _p('wake_max_minutes'))
    memory._save(db, 'proactive_next', memory.iso(at + timedelta(minutes=minutes)))
    db.commit()


def night(at):
    """Inside the quiet hours? Handles windows across midnight (e.g. 23 -> 7). Equal hours means off."""
    start, end, h = _p('quiet_from'), _p('quiet_to'), at.hour
    if start == end:
        return False
    return start <= h < end if start < end else (h >= start or h < end)


def check(db, at=None):
    """Return None if not allowed now, otherwise 'first', 'again' (one follow-up after no reply) or
    'missed' (still no reply after that: a fresh start, spaced further and further apart)."""
    if not _p('enabled') or _p('daily_max') <= 0 or pause.active():
        return None
    at = at or memory.now()
    nxt = _t(db, 'proactive_next')
    if nxt and at < nxt:
        return None
    schedule_next(db, at)
    last = db.execute('SELECT created_at FROM messages WHERE created_at IS NOT NULL AND ' + memory.OK +
                      ' ORDER BY id DESC LIMIT 1').fetchone()
    last_t = memory.parse(last[0]) if last else None
    if last_t and at - last_t < timedelta(minutes=_p('quiet_after_chat_minutes')):
        return None
    if night(at):
        last_user = db.execute("SELECT created_at FROM messages WHERE role='user' AND " + memory.OK +
                               ' ORDER BY id DESC LIMIT 1').fetchone()
        user_t = memory.parse(last_user[0]) if last_user else None
        if not user_t or at - user_t >= timedelta(minutes=NIGHT_AWAKE_MINUTES):
            return None                            # they are probably asleep: don't buzz their phone
    pro = db.execute("SELECT id, created_at FROM messages WHERE source='proactive' ORDER BY id DESC LIMIT 1").fetchone()
    if pro:
        pro_t = memory.parse(pro[1])
        if pro_t and at - pro_t < timedelta(minutes=_p('min_gap_minutes')):
            return None
    today = at.strftime('%Y-%m-%d')
    sent_today = sum(1 for (c,) in db.execute("SELECT created_at FROM messages WHERE source='proactive'")
                     if c and c.startswith(today))
    if sent_today >= _p('daily_max'):
        return None
    last_user = db.execute("SELECT COALESCE(MAX(id),0) FROM messages WHERE role='user' AND " + memory.OK).fetchone()[0]
    unanswered = db.execute("SELECT created_at FROM messages WHERE source='proactive' AND id>? ORDER BY id",
                            (last_user,)).fetchall()
    if len(unanswered) >= 2:
        t = memory.parse(unanswered[-1][0])
        wait = MISSED_BACKOFF_HOURS[min(len(unanswered) - 2, len(MISSED_BACKOFF_HOURS) - 1)]
        if t and at - t < timedelta(hours=wait):
            return None
        return 'missed'
    if len(unanswered) == 1:
        t = memory.parse(unanswered[0][0])
        if t and at - t < timedelta(minutes=_p('nudge_after_minutes')):
            return None
        return 'again'
    return 'first'


def decide(db, llm, system_base, examples, nudge, at=None, invite=None):
    """Ask the model whether to send. Returns (message text or '', shared memory id or None)."""
    at = at or memory.now()
    history = memory.recent(db)
    topic = '\n'.join(c for _, _, c in history[-6:])
    system = memory.build_system(db, system_base, topic, history[0][0] if history else None, at)
    system += ('\n' + stickers.prompt_line(db, optional=True)) if stickers.allowed(db) else ''
    last_reply = next((c for _, r, c in reversed(history) if r == 'assistant'), '') if history else ''
    if style.kaomoji_off(last_reply):
        system += '\n' + lang.T.KAOMOJI_SKIP
    messages = [{'role': 'system', 'content': system}] + examples
    messages += [{'role': r, 'content': c} for _, r, c in history]
    recent = [c for (c,) in db.execute(
        "SELECT content FROM messages WHERE source='proactive' ORDER BY id DESC LIMIT 6")][::-1]
    recent_text = fill(lang.T.RECENT_PROACTIVE, items='\n'.join('- ' + c.replace('\n', ' / ') for c in recent)) \
        if recent else ''
    # The program decides WHEN she shares (quota spread over the day); she decides which one and how to say it.
    found = explore.unshared(db, limit=3) if explore.share_due(db, at) and not invite else []
    shares = fill(lang.T.SHARES, items='\n'.join('[' + str(i) + '] ' + c for i, c in found)) if found else ''
    nudge_text = {'again': lang.T.NUDGE_AGAIN, 'missed': lang.T.NUDGE_MISSED}.get(nudge, lang.T.NUDGE_FIRST)
    how, no_clock = style.opening(lang.T.PRO_OPENINGS)
    extra = '' if found else '\n' + fill(lang.T.PRO_OPENING, how=how)   # when sharing, the find is the opening
    extra += ('\n' + lang.T.PRO_NO_CLOCK) if no_clock else ''
    messages.append({'role': 'system', 'content': fill(lang.T.PROACTIVE, nudge=nudge_text, recent=recent_text,
                                                       shares=shares) + extra +
                     ('\n' + games.invite_prompt(invite) if invite else '')})
    try:
        out = memory.parse_json(llm(messages, 2000, True))   # room for thinking + the json
    except ValueError:                                       # now and then the json comes back cut or missing
        out = memory.parse_json(llm(messages, 3000, True))   # one more try, with more room
    if out.get('send') is not True:
        return '', None
    shared = out.get('shared_id')
    shared = shared if isinstance(shared, int) and any(i == shared for i, _ in found) else None
    return drop_no_reply_tail(str(out.get('message') or '').strip()), shared


NO_REPLY_TAIL_MAX = 16         # a closing line this short that only says "no need to reply" is dropped
NO_REPLY_KEEP = 0.15           # ...except now and then, the way a person sometimes does say it


def drop_no_reply_tail(text, rand=random.random):
    """Her proactive messages kept ending with "不用回，忙你的就好" / "别回" / "不催你". Said every time, it reads
    like a template; the program drops that closing line (unless it is the whole message)."""
    lines = text.split('\n')
    tail = []
    while lines and stickers.TAG_RE.search(lines[-1]) and not stickers.TAG_RE.sub('', lines[-1]).strip():
        tail.insert(0, lines.pop())               # a sticker line at the very end stays where it is
    last = lines[-1].strip() if lines else ''
    if len(lines) < 2 or len(last) > NO_REPLY_TAIL_MAX or rand() < NO_REPLY_KEEP:
        return text
    if any(p in last.lower() for p in lang.T.NO_REPLY_NEEDED):
        return '\n'.join(lines[:-1] + tail).rstrip()
    return text


def record(db, text, at=None):
    db.execute('INSERT INTO messages(role,content,created_at,status,source) VALUES (?,?,?,?,?)',
               ('assistant', text, memory.iso(at or memory.now()), 'ok', 'proactive'))
    db.commit()
