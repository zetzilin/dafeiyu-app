"""Self-directed browsing: the companion wanders the web on her own and remembers what she read.

Budget: shares the daily search quota with chat, but always leaves user_reserve searches for the player.
Pacing spreads the remaining searches over the rest of the day, so the quota is used, not burned.
Only pages that were actually read successfully can become memories.
"""
import json
import random
from datetime import datetime, timedelta

from . import config, lang, memory, pause, web
from .lang import fill

# DeepSeek thinks before it answers and the thinking counts against max_tokens: leave room for both.
PLAN_TOKENS = 2000
REPORT_TOKENS = 3000           # the report lists every page read, with points and feelings
SEARCHES_PER_ROUND = 2         # one search plus an optional follow-up for depth
MIN_GAP_MINUTES = 20
RANDOM_SHARE = 0.6            # chance a round starts from a random area instead of her own pick
TIRED_AFTER = 2               # an area seen this often in the last TIRED_WINDOW rounds gets a rest
TIRED_WINDOW = 5
SEED_DAYS = 14                # a budding interest is forgotten if it doesn't come back within this many days
SEED_HITS = 2                 # times the same kind of thing must catch her eye before it becomes a real interest
SHARE_WORTHY = 4               # interest score (1-5) to get its own memory; lower goes to the daily digest


def user_reserve():
    return config.get('explore', 'user_reserve')


def ensure_table(db):
    db.execute('''CREATE TABLE IF NOT EXISTS explores (
        id INTEGER PRIMARY KEY, created_at TEXT, topic TEXT, why TEXT, query TEXT,
        pages INTEGER, first_action INTEGER, last_action INTEGER)''')
    cols = {r[1] for r in db.execute('PRAGMA table_info(explores)')}
    if 'area' not in cols:
        db.execute('ALTER TABLE explores ADD COLUMN area TEXT')
    if not memory._setting(db, 'interest_fade_v2'):
        # One-time: interests grown under the too-loose 'same area twice' rule fade too (kept, not deleted).
        db.execute("UPDATE memories SET importance=1 WHERE subject='self' AND kind='interest' AND source_type='tool' "
                   "AND status='active' AND importance>1")
        memory._save(db, 'interest_fade_v2', memory.iso(memory.now()))
    if not memory._setting(db, 'interest_fade_v1'):
        # One-time: interests picked up under the old, too-easy rule fade into the background (kept, not deleted).
        db.execute("UPDATE memories SET importance=1 WHERE subject='self' AND kind='interest' AND source_type='tool' "
                   "AND status='active' AND importance>1")
        memory._save(db, 'interest_fade_v1', memory.iso(memory.now()))
    db.commit()


def _left_today(at):
    midnight = datetime(at.year, at.month, at.day, tzinfo=at.tzinfo) + timedelta(days=1)
    return (midnight - at).total_seconds() / 60


def budget(db):
    return web.daily_searches() - user_reserve() - web.searches_today(db)


def due(db, at=None):
    """Pace rounds so the remaining explore budget spreads over the rest of the day."""
    at = at or memory.now()
    if not config.get('explore', 'enabled') or not config.get('web', 'enabled') or pause.active():
        return False
    remaining = budget(db)
    if remaining <= 0:
        return False
    rounds_left = max(1.0, remaining / 1.5)
    gap = max(MIN_GAP_MINUTES, min(180, _left_today(at) / rounds_left))
    last = memory.parse(memory._setting(db, 'explore_last'))
    return last is None or at - last >= timedelta(minutes=gap)


def _recent_topics(db, n=12):
    rows = db.execute('SELECT created_at, topic FROM explores ORDER BY id DESC LIMIT ?', (n,)).fetchall()
    return '\n'.join('- ' + (r[0] or '')[:10] + ' ' + r[1] for r in rows) or lang.T.EXPLORE_NONE


def _tired_areas(db):
    """Areas she has been circling lately, so interests can grow without narrowing into one rut."""
    rows = [r[0] for r in db.execute('SELECT area FROM explores ORDER BY id DESC LIMIT ?', (TIRED_WINDOW,)) if r[0]]
    return sorted({a for a in rows if rows.count(a) >= TIRED_AFTER})


def _direction(db):
    tired = _tired_areas(db)
    areas = [a for a in lang.T.EXPLORE_AREAS if a not in tired]
    if random.random() < RANDOM_SHARE and areas:
        return fill(lang.T.EXPLORE_RANDOM, area=random.choice(areas))
    text = lang.T.EXPLORE_FREE
    if tired:
        text += fill(lang.T.EXPLORE_TIRED, areas=lang.T.DIGEST_SEP.join(tired))
    return text


def run(db, llm, llm_raw, system_base, key, at=None):
    """One browsing round. Returns a short stats string, or None if she chose not to."""
    at = at or memory.now()
    memory._save(db, 'explore_last', memory.iso(at))
    db.commit()
    history = memory.recent(db)
    topic_hint = '\n'.join(c for _, _, c in history[-6:])
    system = memory.build_system(db, system_base, topic_hint, history[0][0] if history else None, at)
    plan = memory.parse_json(llm([{'role': 'system', 'content': system},
                                  {'role': 'user', 'content': fill(lang.T.EXPLORE_PLAN, recent=_recent_topics(db), direction=_direction(db),
                                                                   areas=' / '.join(lang.T.EXPLORE_AREAS))}],
                                 PLAN_TOKENS, True))
    if plan.get('explore') is not True or not str(plan.get('query') or '').strip():
        return None
    topic = str(plan.get('topic') or plan.get('query'))[:100]
    why = str(plan.get('why') or '')[:150]
    query = str(plan.get('query'))[:100]
    area = str(plan.get('area') or '').strip()
    area = area if area in lang.T.EXPLORE_AREAS else ''

    first = db.execute('SELECT COALESCE(MAX(id),0) FROM actions').fetchone()[0]
    searches = max(1, min(SEARCHES_PER_ROUND, budget(db)))
    messages = [{'role': 'system', 'content': system},
                {'role': 'user', 'content': fill(lang.T.EXPLORE_BROWSE, topic=topic, why=why, searches=searches)
                 + fill(lang.T.EXPLORE_FIRST_QUERY, query=query)}]
    state = {'max_searches': searches, 'reads_limit': 2, 'reserve': user_reserve()}
    final = web.chat_with_tools(lambda m, t: llm_raw(m, t, REPORT_TOKENS), messages, db, key, 'explore', None,
                                state=state)
    last = db.execute('SELECT COALESCE(MAX(id),0) FROM actions').fetchone()[0]
    read_ok = {_norm(arg): (aid, note) for aid, arg, note in db.execute(
        "SELECT id,arg,note FROM actions WHERE id>? AND id<=? AND kind='read' AND ok=1", (first, last))}
    try:
        report = memory.parse_json(final)
    except ValueError:
        report = {}
    pages = [p for p in (report.get('pages') or []) if isinstance(p, dict)]
    kept, best = _remember(db, pages, read_ok, topic, at)
    new_interest = str(report.get('new_interest') or '').strip()[:80]
    if new_interest and best >= 5:
        # Only a page she loved plants a seed; it becomes an interest when the same kind of thing comes back.
        _seed_interest(db, new_interest, area, at)
    db.execute('INSERT INTO explores(created_at,topic,why,query,pages,first_action,last_action,area) '
               'VALUES (?,?,?,?,?,?,?,?)', (memory.iso(at), topic, why, query, kept, first + 1, last, area))
    db.commit()
    return 'read ' + str(len(read_ok)) + ' page(s), remembered ' + str(kept)


def _norm(url):
    return url.strip().rstrip('/').replace('://www.', '://').lower()


def _remember(db, pages, read_ok, topic, at):
    """Store what she really read. Unverified pages (not in the action log) are dropped."""
    ts = memory.iso(at)
    day = at.strftime('%Y-%m-%d')
    kept, digest, best = 0, [], 0
    for p in pages:
        url = str(p.get('url') or '').strip()
        if _norm(url) not in read_ok:
            continue
        aid, logged_title = read_ok[_norm(url)]
        title = (str(p.get('title') or '') or logged_title or url)[:80]
        points = str(p.get('points') or '').strip()[:220]
        feeling = str(p.get('feeling') or '').strip()[:120]
        try:
            interest = min(5, max(1, int(p.get('interest', 3))))
        except (TypeError, ValueError):
            interest = 3
        best = max(best, interest)
        if interest >= SHARE_WORTHY:
            content = fill(lang.T.EXPLORE_MEMORY, date=at.strftime(lang.T.EXPLORE_DATE), title=title,
                           points=points.rstrip('。.'),
                           feeling=fill(lang.T.EXPLORE_FEELING, feeling=feeling) if feeling else '', url=url)
            share = str(p.get('share') or '').strip()[:100]
            db.execute('INSERT INTO memories(subject,kind,content,keywords,importance,event_time,created_at,'
                       'updated_at,source_type,action_id,shared) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                       ('self', 'experience', content[:400],
                        json.dumps([topic[:20], title[:20]] + ([share[:40]] if share else []), ensure_ascii=False),
                        interest - 1, day, ts, ts, 'tool', aid, 0))
            kept += 1
        else:
            digest.append(title)
    if digest:
        _digest(db, day, digest, ts)
    return kept, best


def _digest(db, day, titles, ts):
    """One low-importance 'what I browsed today' memory per day, extended in place."""
    row = db.execute("SELECT id, content FROM memories WHERE subject='self' AND source_type='digest' "
                     "AND event_time=? AND status='active'", (day,)).fetchone()
    if row:
        content = (row[1] + lang.T.DIGEST_SEP + lang.T.DIGEST_SEP.join(titles))[:600]
        db.execute('UPDATE memories SET content=?, updated_at=? WHERE id=?', (content, ts, row[0]))
    else:
        db.execute('INSERT INTO memories(subject,kind,content,keywords,importance,event_time,created_at,'
                   'updated_at,source_type) VALUES (?,?,?,?,?,?,?,?,?)',
                   ('self', 'experience', fill(lang.T.DIGEST, day=day, titles=lang.T.DIGEST_SEP.join(titles)),
                    json.dumps(lang.T.DIGEST_KEYWORDS, ensure_ascii=False), 2, day, ts, ts, 'digest'))


def _seed_interest(db, text, area, at):
    """Budding interests live outside memory until the same kind of thing catches her eye again."""
    try:
        seeds = json.loads(memory._setting(db, 'interest_seeds') or '[]')
    except ValueError:
        seeds = []
    since = memory.iso(at - timedelta(days=SEED_DAYS))
    seeds = [x for x in seeds if isinstance(x, dict) and str(x.get('at', '')) >= since]
    g = memory.grams(text)
    # Same kind of thing, not just the same area: with random areas every area comes back within days.
    same = [x for x in seeds if len(g & memory.grams(str(x.get('text', '')))) >= (2 if area and x.get('area') == area else 4)]
    if len(same) + 1 >= SEED_HITS:
        _add_interest(db, text, at)
        seeds = [x for x in seeds if x not in same]
    else:
        seeds.append({'text': text, 'area': area, 'at': memory.iso(at)})
    memory._save(db, 'interest_seeds', json.dumps(seeds[-30:], ensure_ascii=False))


def _add_interest(db, text, at):
    exists = db.execute("SELECT 1 FROM memories WHERE subject='self' AND kind='interest' AND status='active' "
                        "AND content LIKE ?", ('%' + text[:12] + '%',)).fetchone()
    if exists:
        return
    ts = memory.iso(at)
    db.execute('INSERT INTO memories(subject,kind,content,keywords,importance,created_at,updated_at,source_type) '
               'VALUES (?,?,?,?,?,?,?,?)',
               ('self', 'interest', fill(lang.T.NEW_INTEREST, text=text),
                json.dumps([text[:20]], ensure_ascii=False), 3, ts, ts, 'tool'))


# ---------- sharing ----------

SHARE_MIN_IMPORTANCE = 4       # importance = interest - 1, so only pages she rated 5/5 may be brought up unasked
MENTION_OVERLAP = 9            # shared bigrams between a message and a find that count as "already told"


def unshared(db, days=4, limit=2):
    since = memory.iso(memory.now() - timedelta(days=days))
    return db.execute("SELECT id, content FROM memories WHERE subject='self' AND source_type='tool' "
                      "AND kind='experience' AND status='active' AND shared=0 AND importance>=? AND created_at>=? "
                      "ORDER BY importance DESC, id DESC LIMIT ?", (SHARE_MIN_IMPORTANCE, since, limit)).fetchall()


def shares_today(db, at=None):
    day = (at or memory.now()).strftime('%Y-%m-%d')
    saved = memory._setting(db, 'share_count') or ''
    d, _, n = saved.partition('|')
    return int(n) if d == day and n.isdigit() else 0


def note_share(db, at=None):
    at = at or memory.now()
    day = at.strftime('%Y-%m-%d')
    memory._save(db, 'share_count', day + '|' + str(shares_today(db, at) + 1))
    memory._save(db, 'share_last', memory.iso(at))
    memory._save(db, 'share_wait', '1')        # the player's next message tells how this one landed
    db.commit()


SHARE_DAY_HOURS = 16           # the share quota is spread over roughly the waking part of a day


def share_allowed(db, at=None):
    return shares_today(db, at) < config.get('explore', 'share_per_day')


def share_due(db, at=None):
    """True when it's time for her to tell them one of her finds: quota left and enough time since the last one."""
    at = at or memory.now()
    per_day = config.get('explore', 'share_per_day')
    if per_day <= 0 or not share_allowed(db, at):
        return False
    pause = memory.parse(memory._setting(db, 'share_pause_until') or '')
    if pause and at < pause and config.get('explore', 'share_react'):
        return False                           # the last find fell flat: give it a rest
    last = memory.parse(memory._setting(db, 'share_last') or '')
    gap = SHARE_DAY_HOURS / per_day * 2 ** share_cold(db)   # each lukewarm reaction doubles the spacing
    return not last or (at - last) >= timedelta(hours=gap)


# How lukewarm replies slow her sharing down: switch, short-reply length, pause and levels are in Settings
# (explore.share_react / share_cold_chars / share_pause_hours / share_cold_max).
SHARE_LONG = 12                # a reply this long means they engaged
SHARE_REPLY_HOURS = 3         # only a reply within this time counts as a reaction


def share_cold(db):
    if not config.get('explore', 'share_react'):
        return 0
    try:
        return max(0, min(config.get('explore', 'share_cold_max'), int(memory._setting(db, 'share_cold') or 0)))
    except ValueError:
        return 0


def share_reaction(db, text, at=None):
    """Read the player's first reply after one of her shares, like a friend reading the room.
    'warm': they asked or reacted; sharing loosens up again. 'cold': a short "oh ok"; pause a day and space
    later shares out. None: not a reply to a share, or nothing clear."""
    if memory._setting(db, 'share_wait') != '1' or not config.get('explore', 'share_react'):
        return None
    at = at or memory.now()
    memory._save(db, 'share_wait', '0')
    last = memory.parse(memory._setting(db, 'share_last') or '')
    if not last or at - last > timedelta(hours=SHARE_REPLY_HOURS):
        db.commit()
        return None                            # came back hours later: that is not a reaction to the share
    t = (text or '').strip()
    cold = share_cold(db)
    if '?' in t or '？' in t or len(t) >= SHARE_LONG or any(w in t for w in lang.T.SHARE_WARM):
        memory._save(db, 'share_cold', max(0, cold - 1))
        memory._save(db, 'share_pause_until', '')
        verdict = 'warm'
    elif len(t) <= config.get('explore', 'share_cold_chars'):
        memory._save(db, 'share_cold', min(config.get('explore', 'share_cold_max'), cold + 1))
        hours = config.get('explore', 'share_pause_hours')
        memory._save(db, 'share_pause_until', memory.iso(at + timedelta(hours=hours)) if hours else '')
        verdict = 'cold'
    else:
        verdict = None
    db.commit()
    return verdict


def mark_shared(db, memory_id):
    db.execute("UPDATE memories SET shared=1 WHERE id=? AND subject='self'", (memory_id,))
    db.commit()


def _body(content):
    """The part of a find worth comparing: what she read, without the date/title prefix and the URL."""
    for sep in ('》：', '": '):
        if sep in content:
            content = content.split(sep, 1)[1]
            break
    return content.rsplit(' (http', 1)[0].rsplit('（http', 1)[0]


def mark_mentioned(db, text, days=7):
    """Mark finds she already talked about (in chat or on her own) as shared. Returns their ids."""
    tg = memory.grams(text)
    if len(tg) < MENTION_OVERLAP:
        return []
    since = memory.iso(memory.now() - timedelta(days=days))
    ids = [i for i, c in db.execute(
        "SELECT id, content FROM memories WHERE subject='self' AND source_type='tool' AND kind='experience' "
        "AND status='active' AND shared=0 AND created_at>=?", (since,))
        if len(tg & memory.grams(_body(c))) >= MENTION_OVERLAP]
    if ids:
        db.executemany("UPDATE memories SET shared=1 WHERE id=?", [(i,) for i in ids])
        db.commit()
    return ids
