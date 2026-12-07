"""Long-term tidying, so her memory stays useful as it grows.

Two jobs, both triggered by size (not by the calendar, since the app is not always running):
1. Browsing: only the newest N "I read this page" memories stay as they are. Older ones she never told
   the player about are folded, week by week, into one short review in her own words.
2. Chat memories: every M new ones, she goes over what she remembers about the player and herself,
   merges duplicates, closes finished promises and archives small things that no longer matter.

Nothing is deleted: tidied memories get status 'archived' (or 'superseded' when merged) and can be
seen, and restored, on the Memory page. A backup is made before each tidy.
"""
import json
import re
from datetime import timedelta

from . import backup, config, lang, memory
from .lang import fill

BROWSE_WHERE = ("subject='self' AND status='active' AND ((source_type='tool' AND kind='experience') "
                "OR source_type='digest')")
CHAT_SOURCES = "COALESCE(source_type,'chat') IN ('chat','persona')"
MAX_PER_WEEK = 40                      # items per review call: one day fits in one review
REVIEW_TOKENS = 8000                   # room for the model's own thinking plus the answer
MERGE_TOKENS = 8000
MAX_MERGE_ITEMS = 150                  # memories shown to the model per merge pass
ARCHIVABLE = ('experience', 'impression', 'opinion', 'interest')


def _keep():
    return config.get('memory', 'keep_browse')


def _every():
    return config.get('memory', 'merge_every')


SLACK = 10                             # let browsing notes pile up a little before tidying, so it runs ~once a day


def _browse_due(db):
    return len(_browse_candidates(db)) > SLACK


def _browse_candidates(db):
    """Old browsing memories beyond the newest N, excluding ones she already told the player about."""
    rows = db.execute('SELECT id, content, created_at, COALESCE(shared,0), source_type FROM memories WHERE '
                      + BROWSE_WHERE + ' ORDER BY id DESC').fetchall()
    # A day is written up only once all of its notes are old, so each day gets one review, written once.
    recent_days = {_day(r[2]) for r in rows[:_keep()]}
    old = [r for r in rows[_keep():] if _day(r[2]) not in recent_days]
    return [r for r in old if not r[3]][::-1]


def _merge_mark(db):
    try:
        return int(memory._setting(db, 'tidy_merge_mark') or 0)
    except ValueError:
        return 0


def _new_chat_memories(db):
    # Only memories written from chats count; what tidying itself writes (splits, profile lines) does not.
    return db.execute("SELECT COUNT(*) FROM memories WHERE status='active' AND " + CHAT_SOURCES +
                      ' AND src_from IS NOT NULL AND id>?', (_merge_mark(db),)).fetchone()[0]


RETRY_MINUTES = 30


def due(db, at=None):
    retry = memory.parse(memory._setting(db, 'tidy_retry_after') or '')
    if retry and (at or memory.now()) < retry:
        return False
    at = at or memory.now()
    return (_browse_due(db) or _new_chat_memories(db) >= _every() or bool(_week_groups(db, at))
            or bool(_kw_candidates(db)) or bool(_long_memories(db)) or _promise_due(db, at)
            or bool(_day_merge_due(db)) or _profile_due(db, at))


REVIEW_MAX_CHARS = 600


def _day(ts):
    return (memory.parse(ts) or memory.now()).date().isoformat()


def _trim(text, limit):
    """Cut long text at the end of a sentence, never in the middle of a word."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(p) for p in ('。', '！', '？', '. ', '! ', '? ', '；'))
    return cut[:end + 1] if end > limit // 2 else cut.rstrip() + '…'


def _review_batches(db):
    groups = {}
    for row in _browse_candidates(db):
        groups.setdefault(_day(row[2]), []).append(row)
    return sum((len(rows) + MAX_PER_WEEK - 1) // MAX_PER_WEEK for rows in groups.values())


def _review_browse(db, llm, at, stats, progress=None):
    """One short review per day of browsing. Each batch becomes its own review: earlier ones are never rewritten,
    so nothing is lost by being summarised twice."""
    groups = {}
    for row in _browse_candidates(db):
        groups.setdefault(_day(row[2]), []).append(row)
    for day, rows in sorted(groups.items()):
        for pos in range(0, len(rows), MAX_PER_WEEK):
            part = rows[pos:pos + MAX_PER_WEEK]
            if progress:
                progress('review', day)
            items = '\n'.join('- ' + r[1] for r in part)
            raw = llm([{'role': 'system', 'content': fill(lang.T.TIDY_BROWSE)},
                       {'role': 'user', 'content': fill(lang.T.TIDY_BROWSE_INPUT, day=day, items=items)}],
                      REVIEW_TOKENS, True)
            out = memory.parse_json(raw)
            content = _trim(str(out.get('content') or '').strip(), REVIEW_MAX_CHARS)
            if not content:
                raise ValueError('empty review')
            kws = [str(k).strip()[:20] for k in (out.get('keywords') or []) if str(k).strip()][:12]
            ts = memory.iso(at)
            db.execute('INSERT INTO memories(subject,kind,content,keywords,importance,event_time,created_at,'
                       'updated_at,source_type) VALUES (?,?,?,?,?,?,?,?,?)',
                       ('self', 'experience', content, json.dumps(kws, ensure_ascii=False), 3, day, ts, ts, 'review'))
            db.executemany("UPDATE memories SET status='archived', updated_at=? WHERE id=?",
                           [(ts, r[0]) for r in part])
            db.commit()
            stats['browse'] += len(part)
            stats['reviews'] += 1


PROMISE_DAYS = 7


def expire_promises(db, at=None):
    """Her own small promises nobody has brought up for a week are put away (archived, so they can be restored).
    The player's plans can run for weeks; those are closed by the daily promise check once kept or out of date."""
    at = at or memory.now()
    cutoff = memory.iso(at - timedelta(days=PROMISE_DAYS))
    rows = db.execute("SELECT id FROM memories WHERE kind='promise' AND subject='self' AND status='active' "
                      "AND COALESCE(last_used_at, updated_at, created_at) < ?", (cutoff,)).fetchall()
    if rows:
        db.executemany("UPDATE memories SET status='archived', updated_at=? WHERE id=?",
                       [(memory.iso(at), r[0]) for r in rows])
        db.commit()
    return len(rows)


def put_away_faded(db, at=None):
    """Browsing-born interests that never grew (importance faded to 1) are archived, so the 'herself' list only
    shows interests she really has. Restorable from the Memory page."""
    ts = memory.iso(at or memory.now())
    cur = db.execute("UPDATE memories SET status='archived', updated_at=? WHERE subject='self' AND kind='interest' "
                     "AND source_type='tool' AND status='active' AND COALESCE(importance,3)<=1", (ts,))
    db.commit()
    return cur.rowcount


def merge_now_v1(db):
    """One-off: go over all chat memories once more now (duplicates piled up since the last merge)."""
    if memory._setting(db, 'merge_now_v1'):
        return
    memory._save(db, 'tidy_merge_mark', 0)
    memory._save(db, 'merge_now_v1', memory.iso(memory.now()))
    db.execute("DELETE FROM settings WHERE name='tidy_retry_after'")
    db.commit()


def daily_reviews_v1(db):
    """One-off: weekly reviews kept being rewritten and lost details. Retire them and let the browsing notes
    they came from be written up again, one day at a time."""
    if memory._setting(db, 'review_daily_v1'):
        return
    ts = memory.iso(memory.now())
    db.execute("UPDATE memories SET status='superseded', updated_at=? WHERE source_type='review' AND status='active' "
               "AND event_time LIKE '%~%'", (ts,))
    db.execute("UPDATE memories SET status='active' WHERE status='archived' AND subject='self' "
               "AND ((source_type='tool' AND kind='experience') OR source_type='digest') AND COALESCE(shared,0)=0")
    memory._save(db, 'review_daily_v1', ts)
    db.commit()


# ---------- cue words, long memories, promises ----------

KEYWORD_BATCH = 40
LONG_MEMORY = 160                      # characters; longer chat memories are split into single things
MERGED_MAX = 160                       # a merge that comes back longer than this is not applied
PROMISE_CHECK_HOURS = 20               # look over promises about once a day


def _kw_candidates(db):
    """Memories written before cue words existed (one-off), oldest first."""
    until = int(memory._setting(db, 'kw_v2_until') or 0)
    mark = int(memory._setting(db, 'kw_v2_mark') or 0)
    if not until or mark >= until:
        return []
    return db.execute("SELECT id, content, keywords FROM memories WHERE status='active' AND id>? AND id<=? "
                      'ORDER BY id', (mark, until)).fetchall()


def split_kind_v1(db):
    """One-off: the first split kept every piece of a core memory as core, so one-day things such as
    "on 12-01 the user said they felt fine" became permanent. Pieces that start with a date become experiences."""
    if memory._setting(db, 'split_kind_v1'):
        return
    tried = json.loads(memory._setting(db, 'split_tried') or '[]')
    if tried:
        marks = ','.join('?' * len(tried))
        rows = db.execute("SELECT id, content FROM memories WHERE kind='core' AND status='active' "
                          'AND supersedes IN (' + marks + ')', tried).fetchall()
        for i, content in rows:
            if memory.DATED.match(content or ''):
                db.execute("UPDATE memories SET kind='experience', importance=MIN(COALESCE(importance,3),3) "
                           'WHERE id=?', (i,))
    memory._save(db, 'split_kind_v1', memory.iso(memory.now()))
    db.commit()


def mixed_core_v1(db):
    """One-off: undo merges that mixed a profile line with one-day experiences and carried a date into it."""
    if memory._setting(db, 'mixed_core_v1'):
        return
    ts = memory.iso(memory.now())
    rows = db.execute("SELECT id, content, merged_from FROM memories WHERE kind='core' AND status='active' "
                      'AND merged_from IS NOT NULL').fetchall()
    for mid, content, merged in rows:
        try:
            ids = [int(i) for i in json.loads(merged)]
        except (ValueError, TypeError):
            continue
        kinds = {k for (k,) in db.execute('SELECT kind FROM memories WHERE id IN (' + ','.join('?' * len(ids)) + ')', ids)}
        if kinds == {'core'} or not re.search(r'\d{4}-\d{2}-\d{2}', content or ''):
            continue
        db.executemany("UPDATE memories SET status='active', updated_at=? WHERE id=? AND status='superseded'",
                       [(ts, i) for i in ids])
        db.execute("UPDATE memories SET status='superseded', updated_at=? WHERE id=?", (ts, mid))
    memory._save(db, 'mixed_core_v1', ts)
    db.commit()


def keywords_v2(db):
    """One-off: mark every memory that exists now for a fresh set of cue words."""
    if memory._setting(db, 'kw_v2_until'):
        return
    top = db.execute('SELECT COALESCE(MAX(id),0) FROM memories').fetchone()[0]
    memory._save(db, 'kw_v2_until', top or -1)
    memory._save(db, 'kw_v2_mark', 0)
    db.commit()


def _kw_batches(db):
    return -(-len(_kw_candidates(db)) // KEYWORD_BATCH)


def _cue_words(db, llm, stats, progress=None):
    rows = _kw_candidates(db)
    for pos in range(0, len(rows), KEYWORD_BATCH):
        part = rows[pos:pos + KEYWORD_BATCH]
        if progress:
            progress('keywords')
        listing = '\n'.join(str(r[0]) + ': ' + r[1][:300] for r in part)
        out = memory.parse_json(llm([{'role': 'system', 'content': fill(lang.T.TIDY_KEYWORDS)},
                                     {'role': 'user', 'content': fill(lang.T.TIDY_KEYWORDS_INPUT, items=listing)}],
                                    MERGE_TOKENS, True))
        got = out.get('keywords') if isinstance(out, dict) else None
        if not isinstance(got, dict):
            raise ValueError('no keywords')
        for r in part:
            new = got.get(str(r[0])) or got.get(r[0]) or []
            new = [str(k).strip()[:20] for k in new if str(k).strip()] if isinstance(new, list) else []
            if not new:
                continue
            old = memory._keywords(r[2])
            merged = list(dict.fromkeys(new + old))[:12]
            db.execute('UPDATE memories SET keywords=? WHERE id=?', (json.dumps(merged, ensure_ascii=False), r[0]))
            stats['keywords'] = stats.get('keywords', 0) + 1
        memory._save(db, 'kw_v2_mark', part[-1][0])
        db.commit()


def _long_memories(db):
    rows = db.execute('SELECT id, subject, kind, content, importance, event_time, keywords FROM memories '
                      "WHERE status='active' AND " + CHAT_SOURCES).fetchall()
    tried = set(json.loads(memory._setting(db, 'split_tried') or '[]'))
    return [r for r in rows if len(r[3] or '') > LONG_MEMORY and r[0] not in tried][:12]


def _split_long(db, llm, at, stats, progress=None):
    rows = _long_memories(db)
    if not rows:
        return
    if progress:
        progress('split')
    info = {r[0]: r for r in rows}
    listing = '\n'.join(str(r[0]) + ': ' + r[3] for r in rows)
    out = memory.parse_json(llm([{'role': 'system', 'content': fill(lang.T.TIDY_SPLIT)},
                                 {'role': 'user', 'content': fill(lang.T.TIDY_SPLIT_INPUT, items=listing)}],
                                MERGE_TOKENS, True))
    ts = memory.iso(at)
    tried = set(json.loads(memory._setting(db, 'split_tried') or '[]')) | set(info)
    memory._save(db, 'split_tried', json.dumps(sorted(tried)[-500:]))   # each one is tried once
    for item in (out.get('split') or []) if isinstance(out, dict) else []:
        if not isinstance(item, dict):
            continue
        ids = _ids([item.get('id')], set(info))
        parts = [p for p in (item.get('parts') or []) if isinstance(p, dict) and str(p.get('content') or '').strip()]
        if not ids or not parts:
            continue
        r = info[ids[0]]
        texts = [memory._clean(p) for p in parts]
        if sum(len(c) for c, _, _ in texts) < len(r[3]) * 0.5:
            continue                                   # lost too much on the way: keep the original
        for p, (content, kws, _) in zip(parts, texts):
            kind = r[2]
            if kind == 'core' and (p.get('kind') == 'experience' or memory.DATED.match(content)):
                kind = 'experience'                    # a one-day thing split off a core memory is not core
            imp = r[4] or 3 if kind == r[2] else min(r[4] or 3, 3)
            db.execute('INSERT INTO memories(subject,kind,content,keywords,importance,event_time,created_at,'
                       'updated_at,supersedes,source_type) VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (r[1], kind, content, kws, imp, r[5], ts, ts, r[0], 'chat'))
        db.execute("UPDATE memories SET status='superseded', updated_at=? WHERE id=?", (ts, r[0]))
        stats['split'] = stats.get('split', 0) + 1
    db.commit()


def _promise_due(db, at):
    if not db.execute("SELECT 1 FROM memories WHERE kind='promise' AND status='active' LIMIT 1").fetchone():
        return False
    last = memory.parse(memory._setting(db, 'promise_check_at') or '')
    return not last or (at - last) >= timedelta(hours=PROMISE_CHECK_HOURS)


def _check_promises(db, llm, at, stats, progress=None):
    """Promises and plans that were kept, or are long out of date, are closed. Both hers and the player's."""
    promises = db.execute("SELECT id, subject, content, created_at FROM memories WHERE kind='promise' "
                          "AND status='active' ORDER BY id").fetchall()
    if not promises:
        return
    if progress:
        progress('promise')
    since = memory.iso(at - timedelta(days=14))
    summaries = db.execute("SELECT started_at, content FROM summaries WHERE COALESCE(status,'active')='active' "
                           'AND COALESCE(ended_at, created_at) >= ? ORDER BY id DESC LIMIT 30', (since,)).fetchall()[::-1]
    memories = db.execute("SELECT content FROM memories WHERE status='active' AND kind!='promise' AND " + CHAT_SOURCES +
                          ' AND COALESCE(updated_at, created_at) >= ? ORDER BY id DESC LIMIT 60', (since,)).fetchall()[::-1]
    listing = '\n'.join(str(r[0]) + ': [' + r[1] + '] ' + ((r[3] or '')[:10] + ' ') + r[2] for r in promises)
    out = memory.parse_json(llm([{'role': 'system', 'content': fill(lang.T.TIDY_PROMISE)},
                                 {'role': 'user', 'content': fill(
                                     lang.T.TIDY_PROMISE_INPUT, time=memory.human(at), promises=listing,
                                     summaries='\n'.join('- ' + (r[0] or '')[:16].replace('T', ' ') + ' ' + r[1]
                                                         for r in summaries) or lang.T.NONE,
                                     memories='\n'.join('- ' + r[0] for r in memories) or lang.T.NONE)}],
                                MERGE_TOKENS, True))
    if not isinstance(out, dict):
        raise ValueError('not an object')
    allowed = {r[0] for r in promises}
    ts = memory.iso(at)
    done = _ids(out.get('done'), allowed)
    for i in done:
        db.execute("UPDATE memories SET status='done', updated_at=? WHERE id=?", (ts, i))
    for i in _ids(out.get('stale'), allowed - set(done)):
        db.execute("UPDATE memories SET status='archived', updated_at=? WHERE id=?", (ts, i))
        done.append(i)
    stats['done'] += len(done)
    memory._save(db, 'promise_check_at', ts)
    db.commit()


# ---------- one review per day, and her profile of the player ----------

DAY_REVIEW_MAX = 700
PROFILE_EVERY = 10                     # new memories about the player before the profile is looked at again
PROFILE_DAYS = 7
PROFILE_MAX = 12                       # profile lines about the player, at most
PROFILE_LINE_MAX = 90                  # characters


def _dup_review_days(db):
    rows = db.execute("SELECT id, event_time, content, keywords FROM memories WHERE source_type='review' "
                      "AND status='active' ORDER BY id").fetchall()
    days = {}
    for r in rows:
        day = str(r[1] or '')[:10]
        if len(day) == 10 and '~' not in str(r[1]):
            days.setdefault(day, []).append(r)
    return {d: rs for d, rs in days.items() if len(rs) >= 2}


def _merge_day_reviews(db, llm, at, stats, progress=None):
    """Several reviews written for the same day become one. The originals are kept (superseded) and can be
    restored from the Memory page."""
    skip = set(_dup_review_days(db)) - set(_day_merge_due(db))
    for day, rows in sorted(_dup_review_days(db).items()):
        if day in skip:
            continue
        if progress:
            progress('daymerge', day)
        items = '\n'.join('- ' + r[2] for r in rows)
        out = memory.parse_json(llm([{'role': 'system', 'content': fill(lang.T.TIDY_DAYMERGE)},
                                     {'role': 'user', 'content': fill(lang.T.TIDY_DAYMERGE_INPUT, day=day, items=items)}],
                                    REVIEW_TOKENS, True))
        content = _trim(str(out.get('content') or '').strip(), DAY_REVIEW_MAX) if isinstance(out, dict) else ''
        total = sum(len(r[2]) for r in rows)
        if len(content) < min(total, DAY_REVIEW_MAX) * 0.5:
            memory._save(db, 'daymerge_skip_' + day, '1')   # lost too much: keep the separate ones
            db.commit()
            continue
        kws = [str(k).strip()[:20] for k in (out.get('keywords') or []) if str(k).strip()][:12]
        ts = memory.iso(at)
        ids = [r[0] for r in rows]
        db.execute('INSERT INTO memories(subject,kind,content,keywords,importance,event_time,created_at,'
                   'updated_at,source_type,merged_from) VALUES (?,?,?,?,?,?,?,?,?,?)',
                   ('self', 'experience', content, json.dumps(kws, ensure_ascii=False), 3, day, ts, ts, 'review',
                    json.dumps(ids)))
        db.executemany("UPDATE memories SET status='superseded', updated_at=? WHERE id=?", [(ts, i) for i in ids])
        db.commit()
        stats['days'] = stats.get('days', 0) + 1


def _day_merge_due(db):
    return [d for d in _dup_review_days(db) if not memory._setting(db, 'daymerge_skip_' + d)]


def _profile_new(db):
    mark = int(memory._setting(db, 'profile_mark') or 0)
    return db.execute("SELECT COUNT(*) FROM memories WHERE subject='user' AND status='active' AND kind!='core' AND "
                      + CHAT_SOURCES + ' AND id>?', (mark,)).fetchone()[0]


def _profile_due(db, at):
    if not memory._setting(db, 'profile_at'):
        return _profile_new(db) > 0
    new = _profile_new(db)
    last = memory.parse(memory._setting(db, 'profile_at'))
    return new >= PROFILE_EVERY or (new > 0 and (not last or at - last >= timedelta(days=PROFILE_DAYS)))


def _update_profile(db, llm, at, stats, progress=None):
    """Things that keep coming up about the player become fixed profile lines (kind core), which she always has
    in mind. The memories they came from stay as they are."""
    if progress:
        progress('profile')
    core = db.execute("SELECT id, content FROM memories WHERE subject='user' AND kind='core' AND status='active' "
                      'ORDER BY id').fetchall()
    others = db.execute("SELECT id, kind, content FROM memories WHERE subject='user' AND kind!='core' "
                        "AND status='active' AND " + CHAT_SOURCES + ' ORDER BY id DESC LIMIT 120').fetchall()[::-1]
    since = memory.iso(at - timedelta(days=14))
    summaries = db.execute("SELECT id, started_at, content FROM summaries WHERE COALESCE(status,'active')='active' "
                           'AND COALESCE(ended_at, created_at) >= ? ORDER BY id DESC LIMIT 30', (since,)).fetchall()[::-1]
    out = memory.parse_json(llm([{'role': 'system', 'content': fill(lang.T.TIDY_PROFILE)},
                                 {'role': 'user', 'content': fill(
                                     lang.T.TIDY_PROFILE_INPUT, time=memory.human(at),
                                     core='\n'.join(str(r[0]) + ': ' + r[1] for r in core) or lang.T.NONE,
                                     memories='\n'.join(str(r[0]) + ': [' + r[1] + '] ' + r[2] for r in others) or lang.T.NONE,
                                     summaries='\n'.join('s' + str(r[0]) + ': ' + (r[1] or '')[:10] + ' ' + r[2]
                                                         for r in summaries) or lang.T.NONE)}],
                                MERGE_TOKENS, True))
    if not isinstance(out, dict):
        raise ValueError('not an object')
    facts = {r[0] for r in others if r[1] != 'impression'}         # guesses do not count as support
    sums = {'s' + str(r[0]) for r in summaries}

    def support(item):
        got = set()
        for f in item.get('from') or [] if isinstance(item.get('from'), list) else []:
            f = str(f).strip()
            if f in sums:
                got.add(f)
            elif f.isdigit() and int(f) in facts:
                got.add(f)
        return len(got)
    ts = memory.iso(at)
    core_ids = {r[0] for r in core}
    count = len(core)
    for item in out.get('update') or []:
        if not isinstance(item, dict):
            continue
        ids = _ids([item.get('id')], core_ids)
        content, kws, _ = memory._clean(item)
        if not ids or not content or len(content) > PROFILE_LINE_MAX or support(item) < 1:
            continue
        old = db.execute('SELECT importance, keywords FROM memories WHERE id=?', (ids[0],)).fetchone()
        if not memory._keywords(kws):
            kws = old[1]
        db.execute("UPDATE memories SET status='superseded', updated_at=? WHERE id=?", (ts, ids[0]))
        db.execute('INSERT INTO memories(subject,kind,content,keywords,importance,created_at,updated_at,supersedes,'
                   'source_type) VALUES (?,?,?,?,?,?,?,?,?)', ('user', 'core', content, kws, old[0] or 4, ts, ts, ids[0], 'chat'))
        core_ids.discard(ids[0])
        stats['profile'] = stats.get('profile', 0) + 1
    known = [frozenset(memory.grams(r[1])) for r in core]
    known = [k for k in known if k]
    for item in out.get('add') or []:
        if not isinstance(item, dict) or count >= PROFILE_MAX:
            continue
        content, kws, _ = memory._clean(item)
        if not content or len(content) > PROFILE_LINE_MAX or support(item) < 2:
            continue
        g = memory.grams(content)
        if any(k and len(g & k) >= 0.7 * max(1, min(len(g), len(k))) for k in known):
            continue                                   # already in the profile in other words
        db.execute('INSERT INTO memories(subject,kind,content,keywords,importance,created_at,updated_at,source_type) '
                   'VALUES (?,?,?,?,?,?,?,?)', ('user', 'core', content, kws, 4, ts, ts, 'chat'))
        known.append(frozenset(g))
        count += 1
        stats['profile'] = stats.get('profile', 0) + 1
    top = db.execute('SELECT COALESCE(MAX(id),0) FROM memories').fetchone()[0]
    memory._save(db, 'profile_mark', top)
    memory._save(db, 'profile_at', ts)
    db.commit()


def _ids(values, allowed):
    out = []
    for v in values if isinstance(values, list) else []:
        try:
            v = int(v)
        except (TypeError, ValueError):
            continue
        if v in allowed and v not in out:
            out.append(v)
    return out


MERGE_BATCH = 40                       # memories per merge call: a long list made her answer get cut off


def _merge_groups(db):
    """Chat memories split by whom they are about, in batches small enough for one answer."""
    rows = db.execute('SELECT id, subject, kind, content, importance, created_at FROM memories '
                      "WHERE status='active' AND " + CHAT_SOURCES + ' ORDER BY subject, kind, id LIMIT ?',
                      (MAX_MERGE_ITEMS,)).fetchall()
    batches = []
    for subject in ('user', 'self'):
        mine = [r for r in rows if r[1] == subject]
        n = max(1, -(-len(mine) // MERGE_BATCH))          # even batch sizes, same kinds stay together
        size = -(-len(mine) // n) if mine else 0
        batches += [mine[i:i + size] for i in range(0, len(mine), size)] if size else []
    return [b for b in batches if len(b) >= 2]


def _merge_batch(db, llm, at, stats, rows, splits=2):
    info = {r[0]: r for r in rows}
    listing = '\n'.join(str(r[0]) + ': [' + r[1] + '/' + r[2] + '/' + str(r[4]) + '] ' +
                        ((r[5] or '')[:10] + ' ' if r[5] else '') + r[3] for r in rows)
    try:
        raw = llm([{'role': 'system', 'content': fill(lang.T.TIDY_MERGE)},
                   {'role': 'user', 'content': fill(lang.T.TIDY_MERGE_INPUT, time=memory.human(at), items=listing)}],
                  MERGE_TOKENS, True)
        ops = memory.parse_json(raw)
        if not isinstance(ops, dict):
            raise ValueError('not an object')
    except ValueError:
        # Answer cut off or garbled: try again in two smaller halves (at most twice).
        if splits and len(rows) >= 4:
            half = len(rows) // 2
            _merge_batch(db, llm, at, stats, rows[:half], splits - 1)
            _merge_batch(db, llm, at, stats, rows[half:], splits - 1)
            return
        raise
    ts = memory.iso(at)
    used = set()
    allowed = set(info)
    for item in ops.get('merge') or []:
        if not isinstance(item, dict):
            continue
        ids = [i for i in _ids(item.get('ids'), allowed) if i not in used]
        if len(ids) < 2 or len({info[i][1] for i in ids}) != 1:
            continue                                   # only merge memories about the same person
        if 'core' in {info[i][2] for i in ids} and {info[i][2] for i in ids} != {'core'}:
            continue                                   # profile lines stay short: no one-day details mixed in
        content, kws, imp = memory._clean(item)
        if not content or len(content) > MERGED_MAX:
            continue                                   # too long means different things were lumped together
        kinds = {info[i][2] for i in ids}
        kind = item.get('kind') if item.get('kind') in kinds else sorted(kinds)[0]
        imp = max(imp, max(info[i][4] or 3 for i in ids))  # merging never makes something less important
        db.execute('INSERT INTO memories(subject,kind,content,keywords,importance,created_at,updated_at,'
                   'supersedes,source_type,merged_from) VALUES (?,?,?,?,?,?,?,?,?,?)',
                   (info[ids[0]][1], kind, content, kws, imp, ts, ts, ids[0], 'chat', json.dumps(ids)))
        db.executemany("UPDATE memories SET status='superseded', updated_at=? WHERE id=?", [(ts, i) for i in ids])
        used.update(ids)
        stats['merged'] += len(ids)
    for i in _ids(ops.get('done'), allowed - used):
        if info[i][2] == 'promise':
            db.execute("UPDATE memories SET status='done', updated_at=? WHERE id=?", (ts, i))
            used.add(i)
            stats['done'] += 1
    for i in _ids(ops.get('archive'), allowed - used):
        if info[i][2] in ARCHIVABLE and (info[i][4] or 3) <= 3:
            db.execute("UPDATE memories SET status='archived', updated_at=? WHERE id=?", (ts, i))
            stats['archived'] += 1
    db.commit()


def _merge_chat(db, llm, at, stats, progress=None):
    for batch in _merge_groups(db):
        if progress:
            progress('merge', batch[0][1])
        _merge_batch(db, llm, at, stats, batch)
    # New memories written by this pass are already tidy: start counting after them.
    memory._save(db, 'tidy_merge_mark', db.execute("SELECT COALESCE(MAX(id),0) FROM memories").fetchone()[0])
    db.commit()


SUMMARY_KEEP_DAYS = 7                  # chat summaries older than this are folded into one per week


def _old_summaries(db, at=None):
    cutoff = memory.iso((at or memory.now()) - timedelta(days=SUMMARY_KEEP_DAYS))
    return db.execute("SELECT id, src_from, src_to, started_at, ended_at, content FROM summaries "
                      "WHERE COALESCE(status,'active')='active' AND COALESCE(kind,'chunk')='chunk' "
                      "AND COALESCE(ended_at, created_at) < ? ORDER BY id", (cutoff,)).fetchall()


def _week_groups(db, at=None):
    """Old chat summaries by week, only for weeks that are over and wholly past the cutoff, so each
    week is folded once (folding as each summary crosses the line made one weekly summary per chunk)."""
    cutoff = ((at or memory.now()) - timedelta(days=SUMMARY_KEEP_DAYS)).date()
    groups = {}
    for r in _old_summaries(db, at):
        t = memory.parse(r[3] or r[4]) or memory.now()
        start = (t - timedelta(days=t.weekday())).date()
        if start + timedelta(days=6) >= cutoff:
            continue                                  # the week is not wholly old yet: wait for the rest
        groups.setdefault(start.isoformat() + ' ~ ' + (start + timedelta(days=6)).isoformat(), []).append(r)
    return groups


def _weekly_summaries(db, llm, at, stats, progress=None):
    """Fold old chat summaries into one 'what we talked about that week' each. Originals are archived."""
    for label, rows in sorted(_week_groups(db, at).items()):
        if progress:
            progress('week', label[:10])
        # A weekly summary already written for this week (earlier builds made several) is folded in too.
        before = db.execute("SELECT id, content FROM summaries WHERE kind='week' AND COALESCE(status,'active')"
                            "='active' AND started_at=? ORDER BY id", (label[:10] + 'T00:00:00',)).fetchall()
        items = '\n'.join(['- ' + label + '：' + b[1] for b in before] +
                           ['- ' + (r[3] or '')[:16].replace('T', ' ') + '：' + r[5] for r in rows])
        out = memory.parse_json(llm([{'role': 'system', 'content': fill(lang.T.TIDY_WEEK)},
                                     {'role': 'user', 'content': fill(lang.T.TIDY_WEEK_INPUT, week=label,
                                                                      items=items)}], REVIEW_TOKENS, True))
        content = _trim(str(out.get('content') or '').strip(), 900)
        if not content:
            raise ValueError('empty weekly summary')
        ts = memory.iso(at)
        db.execute('INSERT INTO summaries(src_from,src_to,started_at,ended_at,content,created_at,status,kind,'
                   'updated_at) VALUES (?,?,?,?,?,?,?,?,?)',
                   (min(r[1] or 0 for r in rows), max(r[2] or 0 for r in rows), label[:10] + 'T00:00:00',
                    max((r[4] or r[3] or '') for r in rows) or label[-10:] + 'T23:59:59', content,
                    ts, 'active', 'week', ts))
        db.executemany("UPDATE summaries SET status='archived', updated_at=? WHERE id=?",
                       [(ts, r[0]) for r in rows] + [(ts, b[0]) for b in before])
        db.commit()
        stats['weeks'] = stats.get('weeks', 0) + 1


def purge(db, at=None):
    """Delete for good what has sat in the archive longer than the player's setting (0 = never)."""
    days = config.get('memory', 'archive_days')
    if not days:
        return 0
    cutoff = memory.iso((at or memory.now()) - timedelta(days=days))
    n = db.execute("DELETE FROM memories WHERE status IN ('archived','superseded') "
                   "AND COALESCE(updated_at, created_at) < ?", (cutoff,)).rowcount
    n += db.execute("DELETE FROM summaries WHERE status='archived' AND COALESCE(updated_at, created_at) < ?",
                    (cutoff,)).rowcount
    db.commit()
    return n


def purge_chat(db, at=None):
    """Delete raw chat messages older than the player's setting (0 = never).
    Only messages already folded into memories and summaries go, and the newest ones stay as context."""
    days = config.get('memory', 'chat_days')
    if not days:
        return 0
    cursor = int(memory._setting(db, 'memory_cursor', 0) or 0)
    keep = max(config.get('chat', 'context_messages'), 30)
    newest = db.execute('SELECT id FROM messages ORDER BY id DESC LIMIT 1 OFFSET ?', (keep - 1,)).fetchone()
    if not cursor or not newest:
        return 0
    limit = min(cursor, newest[0] - 1)
    cutoff = memory.iso((at or memory.now()) - timedelta(days=days))
    n = db.execute('DELETE FROM messages WHERE id<=? AND created_at IS NOT NULL AND created_at<?',
                   (limit, cutoff)).rowcount
    db.commit()
    return n


def ensure_columns(db):
    cols = {r[1] for r in db.execute('PRAGMA table_info(memories)')}
    if 'merged_from' not in cols:
        db.execute('ALTER TABLE memories ADD COLUMN merged_from TEXT')   # ids a merged memory was made from
        db.commit()
    scols = {r[1] for r in db.execute('PRAGMA table_info(summaries)')}
    for col in ('status', 'kind', 'updated_at'):
        if col not in scols:
            db.execute('ALTER TABLE summaries ADD COLUMN ' + col + ' TEXT')
    db.commit()
    daily_reviews_v1(db)
    merge_now_v1(db)
    keywords_v2(db)
    split_kind_v1(db)
    mixed_core_v1(db)


def run(db, llm, force=False, log=print, at=None, progress=None):
    """Tidy if needed (or when forced). Returns a stats dict, or None when there was nothing to do."""
    at = at or memory.now()
    ensure_columns(db)
    browse_due = _browse_due(db) or (force and bool(_browse_candidates(db)))
    merge_due = _new_chat_memories(db) >= _every() or (force and _new_chat_memories(db) > 0)
    week_due = bool(_week_groups(db, at))
    split_due = bool(_long_memories(db))
    kw_due = bool(_kw_candidates(db))
    promise_due = _promise_due(db, at) or (force and merge_due)
    days_due = len(_day_merge_due(db))
    profile_due = _profile_due(db, at)
    if not (browse_due or merge_due or week_due or split_due or kw_due or promise_due or days_due or profile_due):
        return None
    try:
        backup.make('before-tidy')
    except Exception as exc:
        log('Tidy: backup failed, skipped this time:', type(exc).__name__)
        return None
    stats = {'browse': 0, 'reviews': 0, 'merged': 0, 'done': 0, 'archived': 0}
    steps = int(split_due) + _kw_batches(db) + int(promise_due) + days_due + int(profile_due) + (_review_batches(db) if browse_due else 0) + (len(_merge_groups(db)) if merge_due else 0) + \
        (len(_week_groups(db, at)) if week_due else 0)
    count = {'n': 0}

    def step(phase, label=''):
        count['n'] += 1
        if progress:
            progress(phase, label, count['n'], steps)
    try:
        if split_due:
            _split_long(db, llm, at, stats, step)
        if kw_due:
            _cue_words(db, llm, stats, step)
        if browse_due:
            _review_browse(db, llm, at, stats, step)
        if merge_due:
            _merge_chat(db, llm, at, stats, step)
        if promise_due:
            _check_promises(db, llm, at, stats, step)
        if days_due:
            _merge_day_reviews(db, llm, at, stats, step)
        if profile_due:
            _update_profile(db, llm, at, stats, step)
        if week_due:
            _weekly_summaries(db, llm, at, stats, step)
    except Exception:
        db.rollback()
        memory._save(db, 'tidy_retry_after', memory.iso(at + timedelta(minutes=RETRY_MINUTES)))
        db.commit()
        raise
    memory._save(db, 'tidy_last', memory.iso(at))
    memory._save(db, 'tidy_stats', json.dumps(stats))
    db.execute("DELETE FROM settings WHERE name='tidy_retry_after'")
    db.commit()
    return stats
