"""Long-term memory. Standard library only.

Layers: raw messages (with time/status) -> consolidated memories + chunk summaries.
Retrieval is done by the backend on every request; nothing is "known" unless injected.
"""
import json
import math
import re
import sqlite3
from datetime import datetime, timedelta

from . import config, lang, when
from .lang import fill

SCHEMA_VERSION = 2
RETRY_MINUTES = 3                          # wait after a failed consolidation
MAX_RELEVANT = 8
SUBJECTS = {'user', 'self'}
KINDS = ('core', 'experience', 'person', 'promise', 'impression', 'opinion', 'interest')


def window():
    return config.get('chat', 'context_messages')


def consolidate_every():
    return config.get('memory', 'consolidate_every_rounds') * 2


def idle_minutes():
    return config.get('memory', 'idle_minutes')


# ---------- time ----------

def now():
    return datetime.now().astimezone()          # the player's local time zone


def from_timestamp(ts):
    return datetime.fromtimestamp(ts).astimezone()


def iso(dt):
    return dt.isoformat(timespec='seconds')


def parse(ts):
    try:
        return datetime.fromisoformat(ts) if ts else None
    except ValueError:
        return None


def human(dt, with_time=True):
    s = dt.strftime('%Y-%m-%d') + ' ' + lang.T.WEEKDAYS[dt.weekday()]
    return s + dt.strftime(' %H:%M') if with_time else s


# ---------- schema ----------

def migrate(db, backup_path=None):
    """Add-only migration. Never deletes or rewrites existing rows."""
    db.execute('CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, role TEXT, content TEXT)')
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if version >= SCHEMA_VERSION:
        return False
    if backup_path is not None:
        dest = sqlite3.connect(backup_path)
        db.backup(dest)
        dest.close()
    cols = {r[1] for r in db.execute('PRAGMA table_info(messages)')}
    for name, decl in [('created_at', 'TEXT'), ('tg_id', 'INTEGER'), ('status', 'TEXT'), ('source', 'TEXT')]:
        if name not in cols:
            db.execute('ALTER TABLE messages ADD COLUMN ' + name + ' ' + decl)
    db.executescript('''
    CREATE TABLE IF NOT EXISTS memories (
        id INTEGER PRIMARY KEY,
        subject TEXT NOT NULL,            -- user | self
        kind TEXT NOT NULL,
        content TEXT NOT NULL,
        keywords TEXT DEFAULT '[]',       -- JSON list
        importance INTEGER DEFAULT 3,
        event_time TEXT,
        created_at TEXT,
        updated_at TEXT,
        last_used_at TEXT,
        use_count INTEGER DEFAULT 0,
        status TEXT DEFAULT 'active',     -- active | superseded | done
        supersedes INTEGER,
        suppressed INTEGER DEFAULT 0,     -- legacy, no longer used (boundaries are core memories)
        source_type TEXT DEFAULT 'chat',  -- chat | tool (stage 3)
        src_from INTEGER,
        src_to INTEGER,
        action_id INTEGER,                -- link to a future tool action log
        shared INTEGER                    -- self memories: already told the user? (stage 3/4)
    );
    CREATE INDEX IF NOT EXISTS memories_status ON memories(status);
    CREATE TABLE IF NOT EXISTS summaries (
        id INTEGER PRIMARY KEY,
        src_from INTEGER, src_to INTEGER,
        started_at TEXT, ended_at TEXT,
        content TEXT, created_at TEXT
    );
    ''')
    db.execute('PRAGMA user_version=' + str(SCHEMA_VERSION))
    db.commit()
    return True


def _setting(db, name, default=None):
    row = db.execute('SELECT value FROM settings WHERE name=?', (name,)).fetchone()
    return row[0] if row else default


def _save(db, name, value):
    db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', (name, str(value)))


# ---------- raw records ----------

def log_user(db, text, sent_at=None, tg_id=None):
    cur = db.execute('INSERT INTO messages(role,content,created_at,tg_id,status) VALUES (?,?,?,?,?)',
                     ('user', text, iso(sent_at or now()), tg_id, 'pending'))
    db.commit()
    return cur.lastrowid


def complete(db, user_mid, reply):
    db.execute("UPDATE messages SET status='ok' WHERE id=?", (user_mid,))
    db.execute('INSERT INTO messages(role,content,created_at,status) VALUES (?,?,?,?)',
               ('assistant', reply, iso(now()), 'ok'))
    db.commit()


def fail(db, user_mid):
    db.execute("UPDATE messages SET status='failed' WHERE id=?", (user_mid,))
    db.commit()


OK = "(status IS NULL OR status='ok')"   # NULL = rows from before migration


def recent(db, limit=None):
    limit = limit or window()
    # Raw history before 'context_from' is kept (and still consolidated) but not replayed,
    # so an old speaking style does not leak into the new persona.
    start = int(_setting(db, 'context_from', 0))
    rows = db.execute('SELECT id,role,content FROM messages WHERE ' + OK +
                      ' AND id>? ORDER BY id DESC LIMIT ?', (start, limit)).fetchall()[::-1]
    return rows


def fresh_context(db, tag):
    """One-off: start the recent window after the current last message."""
    if _setting(db, tag):
        return False
    last = db.execute('SELECT COALESCE(MAX(id),0) FROM messages').fetchone()[0]
    _save(db, 'context_from', last)
    _save(db, tag, iso(now()))
    db.commit()
    return True


# ---------- matching ----------



def grams(text):
    out = set()
    for tok in re.findall(r'\w+', (text or '').lower()):
        if tok.isascii():
            if len(tok) >= 2:
                out.add(tok)
        else:
            out.update(tok[i:i + 2] for i in range(len(tok) - 1))
            if len(tok) == 1:
                out.add(tok)
    return out - set(lang.T.STOP_WORDS.split())


def _keywords(row_kw):
    try:
        kws = json.loads(row_kw or '[]')
        return [str(k) for k in kws if str(k).strip()]
    except ValueError:
        return []


def _loose_in(word, text):
    """True when the characters of a short Chinese cue word appear in order in the text, at most one other
    character apart, so 吃饭 also matches 吃完饭 / 吃过饭 / 吃了饭."""
    if len(word) < 2 or len(word) > 4 or word.isascii():
        return False
    pattern = '.?'.join(re.escape(c) for c in word)
    return re.search(pattern, text) is not None


def _cue_stop():
    """Words that come up in almost every message (her name, 'user', 'today'...) prove nothing."""
    s = config.S or {}
    names = {lang.T.NAME, lang.T.SELF_CALL, s.get('name') or '', s.get('self_call') or ''}
    return {w.lower() for w in names if w} | {w.lower() for w in getattr(lang.T, 'CUE_STOP', ())}


def cue_hit(word, query, stop=None):
    w = word.lower().strip()
    if len(w) < 2 or w in (stop if stop is not None else _cue_stop()):
        return False
    if w.isascii():
        return re.search(r'(?<![a-z0-9])' + re.escape(w) + r'(?![a-z0-9])', query) is not None
    return w in query or _loose_in(w, query)


def match_score(query, qgrams, content, keywords):
    stop = _cue_stop()
    strong = any(cue_hit(k, query, stop) for k in keywords)
    mg = grams(content + ' ' + ' '.join(keywords))
    hits = len(qgrams & mg)
    return (1.5 if strong else 0.0) + hits / math.sqrt(max(4, len(qgrams)))


def decay(row_time, importance, at):
    t = parse(row_time)
    if not t:
        return 0.5
    days = max(0.0, (at - t).total_seconds() / 86400)
    return 0.5 ** (days / (15 * max(1, importance)))   # important memories fade slower


MEM_COLS = ('id,subject,kind,content,keywords,importance,event_time,created_at,'
            'updated_at,last_used_at,suppressed')


def _active(db):
    rows = db.execute('SELECT ' + MEM_COLS + " FROM memories WHERE status='active'").fetchall()
    keys = MEM_COLS.split(',')
    return [dict(zip(keys, r)) for r in rows]


# ---------- retrieval ----------

def select(db, query, at=None):
    """Pick memories for this request. Returns dict of lists."""
    at = at or now()
    q = (query or '').lower()
    qg = grams(q)
    picked = {'core': [], 'promise': [], 'self': [], 'relevant': []}
    scored = []
    for m in _active(db):
        kws = _keywords(m['keywords'])
        match = match_score(q, qg, m['content'], kws)
        m['match'] = match
        if m['subject'] == 'user' and m['kind'] == 'core':
            picked['core'].append(m)
        elif m['kind'] == 'promise':
            picked['promise'].append(m)
        elif m['subject'] == 'self' and m['kind'] == 'opinion' and m['importance'] >= 4:
            picked['self'].append(m)
        else:
            fresh = decay(m['last_used_at'] or m['updated_at'] or m['created_at'], m['importance'], at)
            score = match + 0.15 * m['importance'] * fresh
            # Faded memories only come back when the conversation touches them.
            if match >= 0.6 or (m['importance'] >= 5 and fresh > 0.6):
                scored.append((score, m))
    picked['core'].sort(key=lambda m: -m['importance'])
    picked['promise'].sort(key=lambda m: -m['importance'])
    picked['self'].sort(key=lambda m: -m['importance'])
    picked['core'] = _cap(picked['core'], 1200)
    picked['promise'] = picked['promise'][:10]
    picked['self'] = picked['self'][:5]
    scored.sort(key=lambda x: -x[0])
    picked['relevant'] = [m for _, m in scored[:MAX_RELEVANT]]
    return picked


def _cap(items, chars):
    out, used = [], 0
    for m in items:
        used += len(m['content'])
        if used > chars and out:
            break
        out.append(m)
    return out


def mark_used(db, picked, at=None):
    ids = [m['id'] for m in picked['relevant'] if m.get('match', 0) >= 0.6]
    if ids:
        db.executemany('UPDATE memories SET last_used_at=?, use_count=use_count+1 WHERE id=?',
                       [(iso(at or now()), i) for i in ids])
        db.commit()


def _line(m):
    tag = lang.T.KINDS.get(m['kind'], m['kind'])
    when = m['event_time'] or ''
    if not when:
        t = parse(m['created_at'])
        when = fill(lang.T.RECORDED_ON, date=t.strftime('%Y-%m-%d')) if t else ''
    extra = ''
    return '- [' + tag + (('，' + when) if when else '') + extra + '] ' + m['content']


def build_system(db, persona, query, window_from_id=None, at=None):
    at = at or now()
    picked = select(db, query, at)
    mark_used(db, picked, at)
    parts = [persona, lang.T.MEMORY_RULES, '\n' + fill(lang.T.NOW, time=human(at))]
    mem = []
    if picked['core']:
        mem.append(lang.T.SEC_CORE + '\n' + '\n'.join(_line(m) for m in picked['core']))
    if picked['promise']:
        mem.append(lang.T.SEC_PROMISE + '\n' + '\n'.join(_line(m) for m in picked['promise']))
    if picked['self']:
        mem.append(lang.T.SEC_SELF + '\n' + '\n'.join(_line(m) for m in picked['self']))
    if picked['relevant']:
        mem.append(lang.T.SEC_RELEVANT + '\n' + '\n'.join(_line(m) for m in picked['relevant']))
    q = (query or '').lower()
    if any(w in q for w in lang.T.BROWSE_ASK):
        # They asked what she has been reading: let her pick from her recent finds.
        shown = {m['id'] for m in picked['relevant']}
        since = iso(at - timedelta(days=3))
        finds = [c for i, c in db.execute(
            "SELECT id, content FROM memories WHERE subject='self' AND source_type='tool' AND kind='experience' "
            "AND status='active' AND created_at>=? ORDER BY importance DESC, id DESC LIMIT 6", (since,))
            if i not in shown]
        if finds:
            mem.append(lang.T.SEC_BROWSED + '\n' + '\n'.join('- ' + c for c in finds))
    span = when.span(query, at.date())
    then = _then(db, span, window_from_id) if span else None
    if span:
        label = when.label(*span)
        mem.append(fill(lang.T.SEC_THEN, when=label) + '\n' + '\n'.join(then) if then
                   else fill(lang.T.THEN_EMPTY, when=label))
    summ = _summaries(db, query, window_from_id)
    if then:
        summ = [line for line in summ if line not in then]
    if summ:
        mem.append(lang.T.SEC_SUMMARY + '\n' + '\n'.join(summ))
    parts.append('\n' + lang.T.MEMORY_HEADER + '\n' + ('\n\n'.join(mem) if mem else lang.T.MEMORY_EMPTY))
    return '\n'.join(parts)


THEN_MAX = 8
DATED = re.compile(r'\s*\d{4}-\d{2}-\d{2}')


def _then(db, span, window_from_id):
    """Chat summaries and memories from the days asked about, oldest first."""
    first, last = span
    a, b = first.isoformat(), last.isoformat()
    cols = {r[1] for r in db.execute('PRAGMA table_info(summaries)')}
    where = " WHERE COALESCE(status,'active')='active'" if 'status' in cols else ''
    kind = 'kind' if 'kind' in cols else "'chunk'"
    lines = []
    for sid, src_to, started, created, content, k in db.execute(
            'SELECT id,src_to,started_at,created_at,content,' + kind + ' FROM summaries' + where + ' ORDER BY id'):
        t = parse(started or created)
        if not t:
            continue
        day = t.date()
        if k == 'week':
            hit = day <= last and day + timedelta(days=6) >= first
        else:
            hit = first <= day <= last
        if hit:
            lines.append((t, '- ' + human(t, False) + '：' + content))
    picked = []
    chat_ids = {r[0] for r in db.execute("SELECT id FROM memories WHERE status='active' "
                                         "AND COALESCE(source_type,'chat') NOT IN ('tool','digest')")}
    for m in _active(db):
        if m['id'] not in chat_ids or m['subject'] not in SUBJECTS or \
                m['kind'] not in ('experience', 'person', 'promise', 'impression'):
            continue                                      # browsing notes are not what happened between you
        day = str(m['event_time'] or '')[:10]
        if not re.match(r'\d{4}-\d{2}-\d{2}$', day):
            day = str(m['content'] or '')[:10]          # many memories start with their date
        if not re.match(r'\d{4}-\d{2}-\d{2}$', day):
            continue
        if a <= day <= b:
            m['_day'] = datetime.fromisoformat(day)
            picked.append(m)
    picked.sort(key=lambda m: (m['subject'] != 'user', -(m['importance'] or 3)))
    for m in picked[:THEN_MAX]:
        lines.append((m['_day'], _line(m)))
    lines.sort(key=lambda x: (x[0].date(), 0 if x[1].startswith('- [') else 1))
    return [line for _, line in lines][-THEN_MAX * 2:]


def _summaries(db, query, window_from_id):
    cols = {r[1] for r in db.execute('PRAGMA table_info(summaries)')}
    where = " WHERE COALESCE(status,'active')='active'" if 'status' in cols else ''
    rows = db.execute('SELECT id,src_to,started_at,ended_at,content FROM summaries' + where +
                      ' ORDER BY src_to DESC, id DESC').fetchall()
    out, used = [], set()
    # The latest chunk that the recent window no longer fully covers.
    for r in rows:
        if window_from_id is None or r[1] < window_from_id:
            out.append(r)
            used.add(r[0])
            break
    qg = grams(query)
    best = sorted(((match_score(query.lower(), qg, r[4], []), r) for r in rows if r[0] not in used),
                  key=lambda x: -x[0])
    out += [r for s, r in best[:2] if s >= 0.8]
    lines = []
    for r in sorted(out, key=lambda r: r[0]):
        t = parse(r[2])
        lines.append('- ' + (human(t, False) + '：' if t else '') + r[4])
    return lines


# ---------- consolidation ----------

def _pending(db):
    cursor = int(_setting(db, 'memory_cursor', 0))
    return db.execute('SELECT id,role,content,created_at FROM messages WHERE id>? AND ' + OK +
                      ' ORDER BY id LIMIT 60', (cursor,)).fetchall()


def due(db, idle_only=False, at=None):
    at = at or now()
    retry = parse(_setting(db, 'memory_retry_after'))
    if retry and at < retry:
        return False
    rows = _pending(db)
    if not rows:
        return False
    if not idle_only and len(rows) >= consolidate_every():
        return True
    last = parse(rows[-1][3])
    if last is None:                               # pre-migration rows without time
        return len(rows) >= 2
    return (at - last) >= timedelta(minutes=idle_minutes())


def parse_json(raw):
    """Tolerate code fences or text around the JSON object."""
    s = (raw or '').strip()
    start, end = s.find('{'), s.rfind('}')
    if start < 0 or end <= start:
        raise ValueError('no JSON object in model output')
    try:
        return json.loads(s[start:end + 1])
    except ValueError:
        # Two objects back to back, or stray text after the first one: take the first complete object.
        obj, _ = json.JSONDecoder().raw_decode(s[start:])
        return obj


def consolidate(db, llm, at=None, debug_path=None):
    """llm(messages, max_tokens, json_mode) -> str. Returns a short stats dict."""
    at = at or now()
    rows = _pending(db)
    if not rows:
        return None
    chunk = rows[:consolidate_every() * 2]
    notes = _action_notes(db, [r[0] for r in chunk if r[1] == 'user'])
    lines = []
    for r in chunk:
        lines.append((lang.T.SPEAKER_USER if r[1] == 'user' else lang.name()) +
                     ('（' + human(parse(r[3])) + '）' if parse(r[3]) else '') + '：' + r[2])
        lines.extend(notes.get(r[0], []))
    text = '\n'.join(lines)
    existing = _candidates(db, text)
    existing_text = '\n'.join(str(m['id']) + ': [' + m['subject'] + '/' + m['kind'] + '] ' + m['content']
                              for m in existing) or lang.T.NONE
    user_msg = fill(lang.T.CONSOLIDATE_INPUT, time=human(at), existing=existing_text, chat=text)
    raw = ''
    try:
        raw = llm([{'role': 'system', 'content': fill(lang.T.CONSOLIDATE)},
                   {'role': 'user', 'content': user_msg}], 4000, True)
        try:
            ops = parse_json(raw)
        except ValueError:
            if debug_path:   # local only; lets us see what the model actually returned
                with open(debug_path, 'w', encoding='utf-8') as f:
                    f.write(raw or '(empty)')
            raise
        if not isinstance(ops, dict):
            raise ValueError('not an object')
        stats = _apply(db, ops, chunk, {m['id'] for m in existing}, at)
    except Exception:
        db.rollback()
        _save(db, 'memory_retry_after', iso(at + timedelta(minutes=RETRY_MINUTES)))
        db.commit()
        raise
    return stats


def _action_notes(db, msg_ids):
    """Tool use (web.py's actions table) attached to the user message that triggered it."""
    if not msg_ids or not db.execute("SELECT 1 FROM sqlite_master WHERE name='actions'").fetchone():
        return {}
    marks = ','.join('?' * len(msg_ids))
    out = {}
    for mid, kind, arg, ok, note in db.execute(
            'SELECT msg_id,kind,arg,ok,note FROM actions WHERE msg_id IN (' + marks + ') ORDER BY id', msg_ids):
        if kind == 'search':
            line = fill(lang.T.NOTE_SEARCH if ok else lang.T.NOTE_SEARCH_FAIL, arg=arg)
        else:
            line = fill(lang.T.NOTE_READ, title=note or '', url=arg) if ok else fill(lang.T.NOTE_READ_FAIL, url=arg)
        out.setdefault(mid, []).append(line)
    return out


def _candidates(db, text):
    act = _active(db)
    if len(act) <= 150:
        return act
    q = text.lower()
    qg = grams(q)
    keep = [m for m in act if m['kind'] in ('core', 'promise')]
    rest = [m for m in act if m not in keep]
    rest.sort(key=lambda m: -match_score(q, qg, m['content'], _keywords(m['keywords'])))
    return keep + rest[:60]


def _clean(item):
    content = str(item.get('content') or '').strip()[:300]
    kws = item.get('keywords') or []
    kws = [str(k).strip()[:20] for k in kws if str(k).strip()][:12] if isinstance(kws, list) else []
    try:
        imp = min(5, max(1, int(item.get('importance', 3))))
    except (TypeError, ValueError):
        imp = 3
    return content, json.dumps(kws, ensure_ascii=False), imp


def _ids(ops, key, allowed):
    vals = ops.get(key) or []
    out = []
    for v in vals if isinstance(vals, list) else []:
        try:
            v = int(v)
        except (TypeError, ValueError):
            continue
        if v in allowed:
            out.append(v)
    return out


def _apply(db, ops, chunk, allowed, at):
    ts = iso(at)
    src_from, src_to = chunk[0][0], chunk[-1][0]
    stats = {'add': 0, 'update': 0, 'touch': 0, 'done': 0}
    for item in ops.get('add') or []:
        if not isinstance(item, dict):
            continue
        content, kws, imp = _clean(item)
        subject = item.get('subject') if item.get('subject') in SUBJECTS else 'user'
        kind = item.get('kind') if item.get('kind') in KINDS else 'experience'
        if not content:
            continue
        db.execute('INSERT INTO memories(subject,kind,content,keywords,importance,event_time,created_at,'
                   'updated_at,suppressed,src_from,src_to) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (subject, kind, content, kws, imp, (str(item.get('event_time') or '')[:40] or None),
                    ts, ts, 0, src_from, src_to))
        stats['add'] += 1
    for item in ops.get('update') or []:
        if not isinstance(item, dict):
            continue
        try:
            old_id = int(item.get('id'))
        except (TypeError, ValueError):
            continue
        if old_id not in allowed:
            continue
        old = db.execute("SELECT subject,kind,event_time,suppressed,importance,keywords FROM memories "
                         "WHERE id=? AND status='active'", (old_id,)).fetchone()
        content, kws, imp = _clean(item)
        if not old or not content:
            continue
        if 'importance' not in item:
            imp = old[4]
        if not item.get('keywords'):
            kws = old[5]
        db.execute("UPDATE memories SET status='superseded', updated_at=? WHERE id=?", (ts, old_id))
        db.execute('INSERT INTO memories(subject,kind,content,keywords,importance,event_time,created_at,'
                   'updated_at,supersedes,suppressed,src_from,src_to) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                   (old[0], old[1], content, kws, imp, old[2], ts, ts, old_id, old[3], src_from, src_to))
        allowed.discard(old_id)
        stats['update'] += 1
    for i in _ids(ops, 'touch', allowed):
        db.execute('UPDATE memories SET last_used_at=?, use_count=use_count+1 WHERE id=?', (ts, i))
        stats['touch'] += 1
    for i in _ids(ops, 'done', allowed):
        db.execute("UPDATE memories SET status='done', updated_at=? WHERE id=? AND kind='promise'", (ts, i))
        stats['done'] += 1
    summary = str(ops.get('summary') or '').strip()[:500]
    if summary:
        db.execute('INSERT INTO summaries(src_from,src_to,started_at,ended_at,content,created_at) '
                   'VALUES (?,?,?,?,?,?)', (src_from, src_to, chunk[0][3], chunk[-1][3], summary, ts))
    _save(db, 'memory_cursor', src_to)
    db.execute("DELETE FROM settings WHERE name='memory_retry_after'")
    db.commit()
    return stats


# ---------- one-off memory fixes ----------

def persona_v1(db):
    """Switching to the cute persona: retire Dafeiyu's old 'don't act cute' opinion."""
    if _setting(db, 'persona_v1') or lang.T.CODE != 'zh':
        return False
    ts = iso(now())
    rows = db.execute("SELECT id,event_time,importance FROM memories WHERE status='active' AND subject='self' "
                      "AND content LIKE '%硬装可爱%'").fetchall()
    for mid, event_time, imp in rows:
        db.execute("UPDATE memories SET status='superseded', updated_at=? WHERE id=?", (ts, mid))
        db.execute('INSERT INTO memories(subject,kind,content,keywords,importance,event_time,created_at,'
                   'updated_at,supersedes,source_type) VALUES (?,?,?,?,?,?,?,?,?,?)',
                   ('self', 'opinion', '大肥鱼喜欢萌萌地说话、自称“本鱼”，可爱是真心的而不是硬装；'
                    '和用户是平等的伙伴，认真的时候也能收起俏皮；它理解的自主是在授权和规则内主动做事。',
                    json.dumps(['本鱼', '可爱', '性格', '伙伴'], ensure_ascii=False),
                    max(4, imp or 3), event_time, ts, ts, mid, 'persona'))
    _save(db, 'persona_v1', ts)
    db.commit()
    return bool(rows)


def retire_suppressed(db):
    """One-off: drop the old 'don't mention' mechanism. Old flagged memories become inactive
    (kept for traceability, status='retired'); the user removed the late-night one on purpose."""
    if _setting(db, 'retire_suppressed_v1'):
        return 0
    ts = iso(now())
    n = db.execute("UPDATE memories SET status='retired', updated_at=? WHERE status='active' AND suppressed=1",
                   (ts,)).rowcount
    _save(db, 'retire_suppressed_v1', ts)
    db.commit()
    return n


# ---------- export (for S3 backup at migration stage) ----------

def export_jsonl(db, path):
    """Write all messages, memories and summaries as JSON lines. Settings are excluded."""
    with open(path, 'w', encoding='utf-8') as f:
        for table in ('messages', 'memories', 'summaries'):
            cur = db.execute('SELECT * FROM ' + table + ' ORDER BY id')
            keys = [d[0] for d in cur.description]
            for row in cur:
                f.write(json.dumps({'table': table, **dict(zip(keys, row))}, ensure_ascii=False) + '\n')
