"""Read-only views of memories for the launcher's Memory page. Never writes."""
import json
import re
import sqlite3

from . import config



def _db():
    path = config.db_path()
    if not path.exists():
        return None
    return sqlite3.connect('file:' + str(path) + '?mode=ro', uri=True, timeout=5)


def _has(db, table):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone())


def overview():
    db = _db()
    out = {'user': 0, 'self': 0, 'browse': 0, 'summaries': 0, 'last': '', 'archived': 0, 'tidy_last': '',
           'tidy_stats': {}}
    if not db:
        return out
    try:
        if _has(db, 'memories'):
            out['user'] = db.execute("SELECT COUNT(*) FROM memories WHERE status='active' AND subject='user'").fetchone()[0]
            out['self'] = db.execute("SELECT COUNT(*) FROM memories WHERE status='active' AND subject='self' "
                                     "AND COALESCE(source_type,'chat') NOT IN ('digest','review') "
                                     "AND NOT (source_type='tool' AND kind='experience')").fetchone()[0]
            out['archived'] = db.execute("SELECT COUNT(*) FROM memories WHERE status='archived'").fetchone()[0]
            for name in ('tidy_last', 'tidy_stats'):
                row = db.execute('SELECT value FROM settings WHERE name=?', (name,)).fetchone()
                if row and name == 'tidy_stats':
                    try:
                        out[name] = json.loads(row[0])
                    except ValueError:
                        pass
                elif row:
                    out[name] = row[0]
            out['browse'] = db.execute("SELECT COUNT(*) FROM memories WHERE status='active' AND subject='self' "
                                       "AND source_type='tool' AND kind='experience'").fetchone()[0]
            out['kinds'] = dict(db.execute("SELECT kind, COUNT(*) FROM memories WHERE status='active' "
                                           "AND subject='user' GROUP BY kind").fetchall())
        if _has(db, 'summaries'):
            active = " WHERE COALESCE(status,'active')='active'" if 'status' in _cols(db, 'summaries') else ''
            row = db.execute('SELECT COUNT(*), MAX(created_at) FROM summaries' + active).fetchone()
            out['summaries'], out['last'] = row[0], row[1] or ''
    finally:
        db.close()
    return out


LEAD_DATE = re.compile(r'^\s*(\d{4}-\d{1,2}-\d{1,2})[\s，,：:]*')


def _split_date(content, fallback):
    """Memories often begin with their own date. Show it once, on the card, not twice."""
    m = LEAD_DATE.match(content or '')
    if m and len(content) > m.end():
        return content[m.end():], m.group(1)
    return content, fallback


def _cols(db, table):
    return {r[1] for r in db.execute('PRAGMA table_info(' + table + ')')}


def _history(db, mid):
    """Older versions of a corrected memory, newest first."""
    out, seen = [], set()
    row = db.execute('SELECT supersedes FROM memories WHERE id=?', (mid,)).fetchone()
    prev = row[0] if row else None
    while prev and prev not in seen and len(out) < 10:
        seen.add(prev)
        r = db.execute('SELECT content, created_at, supersedes FROM memories WHERE id=?', (prev,)).fetchone()
        if not r:
            break
        text, day = _split_date(r[0], (r[1] or '')[:10])
        out.append({'content': text, 'date': day})
        prev = r[2]
    return out


def list_memories(tab, kind='', query='', limit=200):
    db = _db()
    if not db or not _has(db, 'memories'):
        return []
    q = '%' + (query or '').strip() + '%'
    try:
        if tab == 'summaries':
            if not _has(db, 'summaries'):
                return []
            has = 'status' in _cols(db, 'summaries')
            rows = db.execute('SELECT id, started_at, ended_at, content, ' + ("COALESCE(kind,'chunk')" if has else "'chunk'") +
                              ' FROM summaries WHERE content LIKE ?' +
                              (" AND COALESCE(status,'active')='active'" if has else '') +
                              ' ORDER BY COALESCE(ended_at, started_at) DESC, id DESC LIMIT ?', (q, limit)).fetchall()
            return [{'id': r[0], 'date': (r[1] or r[2] or '')[:16].replace('T', ' '), 'day': (r[2] or r[1] or '')[:10],
                     'content': r[3], 'week': r[4] == 'week',
                     'range': ((r[1] or '')[:10] + ' ~ ' + (r[2] or '')[:10]) if r[4] == 'week' else ''} for r in rows]
        if tab == 'archived':
            rows = db.execute("SELECT id, subject, kind, content, updated_at, COALESCE(source_type,'chat') "
                              "FROM memories WHERE status='archived' AND content LIKE ? ORDER BY updated_at DESC, "
                              "id DESC LIMIT ?", (q, limit)).fetchall()
            out = [{'id': r[0], 'subject': r[1], 'kind': r[2], 'content': _split_date(r[3], '')[0], 'date': (r[4] or '')[:10],
                    'browse': r[5] in ('tool', 'digest')} for r in rows]
            if 'status' in _cols(db, 'summaries'):
                out += [{'id': 's' + str(r[0]), 'summary': True, 'content': r[1], 'date': (r[2] or '')[:10]}
                        for r in db.execute("SELECT id, content, updated_at FROM summaries WHERE status='archived' "
                                            'AND content LIKE ? ORDER BY updated_at DESC LIMIT ?', (q, limit))]
                out.sort(key=lambda m: m['date'], reverse=True)
            return out
        if tab == 'browse':
            reviews = db.execute("SELECT id, event_time, content FROM memories WHERE status='active' AND "
                                 "subject='self' AND source_type='review' AND content LIKE ? ORDER BY event_time DESC, id DESC",
                                 (q,)).fetchall()
            rows = db.execute(
                "SELECT m.id, m.created_at, m.content, m.importance, m.shared, m.action_id FROM memories m "
                "WHERE m.status='active' AND m.subject='self' AND m.source_type='tool' AND m.kind='experience' "
                "AND m.content LIKE ? ORDER BY m.id DESC LIMIT ?", (q, limit)).fetchall()
            out = []
            for mid, created, content, imp, shared, aid in rows:
                url, title, topic = '', '', ''
                if aid and _has(db, 'actions'):
                    a = db.execute('SELECT arg, note FROM actions WHERE id=?', (aid,)).fetchone()
                    if a:
                        url, title = a
                if aid and _has(db, 'explores'):
                    e = db.execute('SELECT topic FROM explores WHERE first_action<=? AND last_action>=? '
                                   'ORDER BY id DESC LIMIT 1', (aid, aid)).fetchone()
                    topic = e[0] if e else ''
                out.append({'id': mid, 'date': (created or '')[:16].replace('T', ' '), 'content': content,
                            'importance': imp, 'shared': bool(shared), 'url': url, 'title': title, 'topic': topic})
            return [{'id': r[0], 'date': r[1] or '', 'content': r[2], 'review': True} for r in reviews] + out
        subject = 'user' if tab == 'user' else 'self'
        has_merge = 'merged_from' in {r[1] for r in db.execute('PRAGMA table_info(memories)')}
        sql = ("SELECT id, kind, content, importance, created_at, supersedes, " +
               ("merged_from" if has_merge else "NULL") + " FROM memories "
               "WHERE status='active' AND subject=? AND content LIKE ?")
        args = [subject, q]
        if subject == 'self':
            sql += " AND COALESCE(source_type,'chat') NOT IN ('digest','review') AND NOT (source_type='tool' AND kind='experience')"
        if kind:
            sql += ' AND kind=?'
            args.append(kind)
        sql += ' ORDER BY importance DESC, id DESC LIMIT ?'
        args.append(limit)
        out = []
        for mid, k, content, imp, created, sup, merged in db.execute(sql, args).fetchall():
            parts = []
            if merged:
                try:
                    ids = [int(i) for i in json.loads(merged)][:20]
                except (ValueError, TypeError):
                    ids = []
                for i in ids:
                    r = db.execute('SELECT content, created_at FROM memories WHERE id=?', (i,)).fetchone()
                    if r:
                        text, day = _split_date(r[0], (r[1] or '')[:10])
                        parts.append({'content': text, 'date': day})
            content, day = _split_date(content, (created or '')[:10])
            out.append({'id': mid, 'kind': k, 'content': content, 'importance': imp or 3,
                        'date': day, 'merged': parts,
                        'history': [] if parts else (_history(db, mid) if sup else [])})
        return out
    finally:
        db.close()
